"""Everything around the lead agent that touches the outside world.

The agent reads a case and returns an outcome (``agent.py``). This module is
the code on either side of it:

    load the thread -> build the case -> ask the agent -> put the outcome
    into the conversation -> send automatically or wait for approval

The split matters for safety. The agent reads text written by strangers, so it
is given nothing private and no way to act. Every decision with consequences
is made here, in code, from facts the lead cannot influence:

- **Who a reply goes to** is the reply address of the lead's latest message,
  and only if that address is a Zillow relay. It is fixed before the agent
  runs and stored with the conversation. An approver can edit the words of a
  reply, never its recipient.
- **Whether a reply needs approval** comes from this agent's own settings.
  Approval defaults on. Explicitly opting out enables `auto_reply.py`, with
  fixed recipient/thread checks and a durable send reservation. Escalations
  and uncertain deliveries still go to the team.

- **Showings agreed in the thread** are booked, moved and cancelled by code
  from the decision, only while the booking service's switch
  ``lead_agent_uses_open_times`` is on (``showing_bookings/lead_bookings.py``).
  A reply that confirms a time books it just before it is sent, and is not
  sent if the time is refused; see ``apply_approval``. The automatic send
  sends a reply that would change a booking only when the setting for its
  kind is on, and books it the same way (``auto_reply``).
- **An email reaches a lead only from production.** A preview's database is
  a copy of production's, so its threads are real people's. Anywhere else an
  approved reply is captured, not sent (``captures_lead_email``, the booking
  guard's own rule): it is saved on the conversation as a sent one would be,
  marked ``captured``, and settles its booking as capture mode settles a
  captured notice, as if it had gone out. ``send_thread_email``, the one Gmail
  call, refuses outside production too.

A conversation saved by this module is marked with ``HANDLER``. Approvals for
it are applied here (``apply_approval``) and never resume a model: the reply
that was approved is the reply that is sent.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

import logfire
from fastapi import HTTPException
from googleapiclient.errors import HttpError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.agent_conversations.hitl import ApprovalDecision
from api.src.agent_conversations.identity import AGENT_NAME, TRIGGER_BOT_ID
from api.src.agent_conversations.models import (
    AgentConversation,
    extract_pending_approval_from_messages,
    get_conversation_messages,
    save_agent_conversation,
)
from api.src.agent_conversations.push.service import notify_pending_approval
from api.src.database.database import AsyncSessionFactory
from api.src.google.common.config import (
    GOOGLE_DELEGATION_EMAIL,
    SHARED_EXTERNAL_EMAIL,
)
from api.src.google.common.service_account_auth import get_delegated_credentials
from api.src.google.gmail.service import send_email as _send_email
from api.src.google.gmail.threading import GMAIL_SCOPES, _get_threading_headers
from api.src.showing_bookings import guard, lead_bookings, lead_contacts
from api.src.showing_bookings.lead_tours import (
    lead_booking_for,
    own_showings_now,
    tour_source_for_lead_agent,
)
from api.src.showing_bookings.settings import current_environment, read_test_recipients
from api.src.utils import team_links
from api.src.utils.background_tasks import create_logged_task
from api.src.zillow_leads import listing_data, reply_links
from api.src.zillow_leads.agent import (
    LEAD_AGENT_MODEL,
    Escalate,
    LeadFacts,
    NoReply,
    Reply,
    TourState,
    respond,
)
from api.src.zillow_leads.case import (
    OwnShowing,
    TourSlot,
    build_case,
    case_record,
    render_case,
)
from api.src.zillow_leads.identity import HANDLER
from api.src.zillow_leads.relay import relay_address
from api.src.zillow_leads.thread import LeadThread, load_lead_thread
from api.src.zillow_leads.tours import NoTours, TourSource, tours_for_case

# Where open tour times and booked tours come from while the booking service's
# switch is off (``showing_bookings/lead_tours.py``): nothing open, nothing booked.
TOUR_SOURCE: TourSource = NoTours()
# Names of the two cards a person sees. Neither is a tool the model can call.
# The send card is approved or rejected. The other is a task for the team: a
# person marks it handled, or hands the thread on (``handoff.py``).
SEND_REPLY = "send_lead_reply"
ASK_TEAM = "lead_needs_a_person"
# A phone shows about this much of a push before cutting it off.
PUSH_BODY_LIMIT = 180
# Added to an approval's result when its booking links were given this thread's token.
LINKS_FIXED = (
    "The booking link was given this lead's own token, so a booking through it shows on their page."
)


@dataclass(frozen=True)
class ReplyRoute:
    """Where a reply to this thread goes. Decided by code, from the thread."""

    to: str
    subject: str
    reply_to_message_id: str  # the lead's latest message, in the shared mailbox


@dataclass(frozen=True)
class Delivery:
    """What sending a reply did: the line saved in the conversation, and whether
    it was captured here instead of sent (outside production)."""

    text: str
    captured: bool = False


class NotProduction(RuntimeError):
    """An email to a lead was refused before Gmail, because this is not production."""


@dataclass(frozen=True)
class Handled:
    """What happened to a thread."""

    persisted: bool
    action: str  # reply, no_reply, escalate, or skipped
    pending: bool = False


def unusable_data_escalation(problem: str) -> Escalate:
    """The outcome when listing data cannot be used: a person, with the reason.

    Decided by code, without the agent. An agent with no facts could only
    escalate or guess, and the person needs to know the data is the cause.
    """
    return Escalate(
        lead=LeadFacts(),
        tour=TourState(),
        reason="Listing data could not be used, so no reply was drafted.",
        question=(
            f"The lead agent's listing data (the rental_listings table) cannot be used: {problem}. "
            "Every lead comes to a person until it is fixed. Please fix the data, then "
            "answer this lead."
        ),
    )


def reply_route(thread: LeadThread) -> ReplyRoute | None:
    """Where to answer the lead's latest message, or None if there is nowhere safe.

    A reply goes only to a Zillow relay address. Zillow gives each lead one,
    and answering it is the only kind of outbound email this module sends, so
    an address anywhere else (a lead's own mailbox, one of ours, a no-reply
    sender) is refused here and the thread goes to a person.
    """
    lead_messages = [message for message in thread.messages if not message.from_sernia]
    if not lead_messages:
        return None
    latest = lead_messages[-1]
    address = relay_address(latest.reply_to or latest.from_address)
    if address is None:
        return None
    subject = latest.subject.strip()
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    return ReplyRoute(to=address, subject=subject, reply_to_message_id=latest.message_id)


def _call(tool_name: str, args: dict[str, Any]) -> ToolCallPart:
    return ToolCallPart(
        tool_name=tool_name, args=json.dumps(args), tool_call_id=f"lead-{uuid.uuid4().hex}"
    )


def conversation_for(
    case_text: str, outcome: Reply | NoReply | Escalate, route: ReplyRoute | None
) -> list[ModelMessage]:
    """The outcome as a conversation the approval screen can show.

    A reply or an escalation becomes a pending call for a person to decide.
    ``to`` and ``subject`` are on the card so the approver can see them; they
    are for display, and the send uses the stored route.
    """
    request = ModelRequest(parts=[UserPromptPart(content=case_text)])
    if isinstance(outcome, Reply) and route is not None:
        part: ToolCallPart | TextPart = _call(
            SEND_REPLY,
            {
                "to": route.to,
                "subject": route.subject,
                "body": outcome.reply_body,
                "why": outcome.reason,
                "team_notes": outcome.team_notes,
            },
        )
    elif isinstance(outcome, NoReply):
        part = TextPart(content=f"No reply needed. {outcome.reason}")
    else:
        question = (
            outcome.question
            if isinstance(outcome, Escalate)
            else "A reply was drafted, but this thread has no Zillow address to send it to."
        )
        part = _call(
            ASK_TEAM,
            {"question": question, "why": outcome.reason, "team_notes": outcome.team_notes},
        )
    return [request, ModelResponse(parts=[part], model_name=LEAD_AGENT_MODEL)]


async def handle_thread(
    thread_id: str, *, conversation_id: str, metadata: dict[str, Any]
) -> Handled | None:
    """Run the lead agent, save its outcome, and apply its delivery setting.

    Returns None when the thread cannot be loaded, so the queue retries. Errors
    from Gmail or the model propagate for the same reason.
    """
    thread = await load_lead_thread(thread_id)
    if thread is None or not thread.messages:
        return None
    if thread.messages[-1].from_sernia:
        # Someone on the team answered while this was queued. Nothing is owed.
        logfire.info("zillow lead: already answered, skipping", thread_id=thread_id)
        return Handled(persisted=True, action="skipped")

    now = datetime.now(UTC)
    loaded = await listing_data.load()
    source = await tour_source_for_lead_agent(fallback=TOUR_SOURCE)
    tours = await tours_for_case(source, loaded.data, now)
    # The thread's own booking links and showings: only from the booking source.
    lead = await lead_booking_for(source, thread_id, loaded.data, now)
    case = build_case(
        thread,
        loaded.data,
        now=now,
        slots=tours.open_times,
        booked_tours=tours.booked,
        booking_links=lead.booking_links if lead else None,
        own_showings=lead.own_showings if lead else None,
    )
    if loaded.problem:
        outcome: Reply | NoReply | Escalate = unusable_data_escalation(loaded.problem)
    else:
        outcome = await respond(case)
    route = reply_route(thread)
    if isinstance(outcome, Reply):
        tour = outcome.tour
        slot = next(
            (
                item
                for item in case.offerable_slots
                if item.unit == outcome.lead.unit and item.start == tour.start
            ),
            None,
        )
        if tour.offered_units:
            outcome.team_notes.append(
                "Offer only, no extra reservation yet: " + ", ".join(tour.offered_units)
            )
        if (
            slot
            and slot.meeting
            and tour.status in ("confirmed", "rescheduled")
            and not tour.virtual
        ):
            if (
                "meet outside" not in outcome.reply_body.lower()
                or slot.meeting not in outcome.reply_body
            ):
                outcome.reply_body = (
                    f"Please meet outside the front entrance of {slot.meeting}.\n\n"
                    + outcome.reply_body
                )
            if slot.automatic or tour.additional_units or slot.also_available:
                extras = [key for key in slot.automatic if key not in tour.additional_units]
                outcome.team_notes.append(
                    f"Meet outside {slot.meeting}. Requested: {', '.join([slot.unit, *tour.additional_units])}. Optional: {', '.join(extras) or 'none'}."
                )
    messages = conversation_for(render_case(case), outcome, route)
    if isinstance(outcome, Reply) and route is not None:
        # The send card says what sending it does to the showings, before anyone
        # approves (switch on, and only when it changes something).
        plan = await lead_bookings.plan_reply(
            conversation_id=conversation_id,
            thread_id=thread_id,
            lead=outcome.lead,
            tour=outcome.tour,
            listed_units=[listing.unit for listing in case.listings],
            now=now,
        )
        if plan is not None:
            add_card_notes(messages, [plan.note(case.timezone)])
    if isinstance(outcome, Escalate):
        # An escalation books and cancels nothing; when it records the tour as
        # cancelled, its card says what the thread still has booked.
        still = await lead_bookings.still_booked(
            thread_id=thread_id, lead=outcome.lead, tour=outcome.tour, now=now
        )
        if still:
            add_card_notes(
                messages,
                [
                    f"Still booked for {outcome.lead.unit}: "
                    + ", ".join(_when(start, case.timezone) for start in still)
                    + ". Cancel it on the Booking settings tab if the lead cancelled."
                ],
            )
    pending = extract_pending_approval_from_messages(messages)

    stored = {
        **metadata,
        "handler": HANDLER,
        "lead_thread_id": thread_id,
        "outcome": outcome.model_dump(mode="json"),
        # The structured case the outcome was decided on, so it can be rebuilt
        # (``case.case_from_record``) and replayed as an eval scenario.
        "case": case_record(case),
        # The route the send will use. Stored here, not read back from the
        # card, so nothing typed into an approval can redirect a reply.
        "reply_route": (
            {
                "to": route.to,
                "subject": route.subject,
                "reply_to_message_id": route.reply_to_message_id,
            }
            if route
            else None
        ),
    }
    try:
        async with AsyncSessionFactory() as session:
            await save_agent_conversation(
                session,
                conversation_id=conversation_id,
                agent_name=AGENT_NAME,
                messages=messages,
                clerk_user_id=TRIGGER_BOT_ID,
                metadata=stored,
            )
        persisted = True
    except Exception:
        logfire.exception("zillow lead: conversation not saved", conversation_id=conversation_id)
        persisted = False

    if persisted and outcome.lead.phone and outcome.lead.unit:
        # The property becomes the Quo company. Use only the case's own spelling.
        named = outcome.lead.unit.strip().casefold()
        units = [listing.unit for listing in case.listings] + case.rented_units
        unit = next((key for key in units if key.casefold() == named), None)
        if unit is not None:
            await lead_contacts.queue_zillow_lead(
                thread_id,
                name=outcome.lead.name,
                phone=outcome.lead.phone,
                unit=unit,
                now=now,
            )

    if persisted and isinstance(outcome, NoReply):
        # Nothing is sent, so nothing waits: a lead who wrote that they cannot
        # come has the thread's showing at that unit cancelled now.
        cancelled = await lead_bookings.cancel_from_decision(
            thread_id=thread_id, lead=outcome.lead, tour=outcome.tour, now=now
        )
        if cancelled is not None:
            await record_booking(conversation_id, cancelled.record())

    if persisted and isinstance(outcome, Reply) and route is not None:
        from api.src.zillow_leads.auto_reply import maybe_send_reply

        try:
            await maybe_send_reply(conversation_id, case, outcome)
        except Exception:
            logfire.exception(
                "zillow lead: automatic delivery held for review", conversation_id=conversation_id
            )
        # Delivery may have resolved the send card or replaced it with an
        # inspect-only task. Notify about what is actually waiting now.
        async with AsyncSessionFactory() as session:
            messages = await get_conversation_messages(conversation_id, None, session=session)
        pending = extract_pending_approval_from_messages(messages)

    if pending and persisted:
        first = pending[0]
        create_logged_task(
            notify_pending_approval(
                conversation_id=conversation_id,
                tool_name=first["tool_name"],
                tool_args=first.get("args"),
                # The lead's page, where the card is decided beside the lead's
                # emails and showings.
                url=team_links.lead_thread_path(thread_id),
                **push_text(first),
            ),
            name="notify_pending_approval",
        )
    logfire.info(
        "zillow lead: handled",
        thread_id=thread_id,
        conversation_id=conversation_id,
        action=outcome.action,
        pending=bool(pending),
    )
    return Handled(persisted=persisted, action=outcome.action, pending=bool(pending))


def push_text(card: dict[str, Any]) -> dict[str, str]:
    """The words of the push for a waiting card, where the default would mislead.

    An escalation asks for a person, not for an approval: nothing on it can be
    approved. Its push says so and carries the question. A drafted reply keeps
    the default approval push, which names its recipient and subject.
    """
    if card["tool_name"] != ASK_TEAM:
        return {}
    question = " ".join(str((card.get("args") or {}).get("question") or "").split())
    if len(question) > PUSH_BODY_LIMIT:
        question = question[: PUSH_BODY_LIMIT - 1].rstrip() + "…"
    return {"title": "Lead needs a person", "body": question or "Open it to see why."}


def _when(start: datetime, timezone: str) -> str:
    local = start.astimezone(ZoneInfo(timezone))
    return f"{local:%A, %B} {local.day} at {local.strftime('%I:%M %p').lstrip('0')}"


def add_card_notes(
    messages: list[ModelMessage], notes: list[str], tool_call_id: str | None = None
) -> None:
    """Add lines to the team notes of a pending card (by default every pending card)."""
    pending = {
        item["tool_call_id"]
        for item in extract_pending_approval_from_messages(messages)
        if tool_call_id is None or item["tool_call_id"] == tool_call_id
    }
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolCallPart) and part.tool_call_id in pending:
                args = part.args_as_dict()
                args["team_notes"] = [*args.get("team_notes", []), *notes]
                part.args = json.dumps(args)


async def record_booking(
    conversation_id: str, record: dict[str, Any], text: str | None = None
) -> None:
    """Save what a decision did to the thread's showings on its conversation.

    Under the conversation's row lock, after the send or the cancellation has
    happened, as ``showing_booking`` in its metadata, with an optional line in
    the conversation. Logged, never raised: the booking itself is saved already.
    """
    try:
        async with AsyncSessionFactory() as session:
            await session.get(
                AgentConversation, conversation_id, with_for_update=True, populate_existing=True
            )
            messages = await get_conversation_messages(conversation_id, None, session=session)
            if text:
                messages.append(ModelResponse(parts=[TextPart(content=text)]))
            await save_agent_conversation(
                session,
                conversation_id=conversation_id,
                agent_name=AGENT_NAME,
                messages=messages,
                metadata={"showing_booking": record},
            )
    except Exception:
        logfire.exception(
            "zillow lead: showing booking not recorded", conversation_id=conversation_id
        )


def send_result(error: BaseException) -> Literal["failed", "uncertain"]:
    """Whether a failed send certainly sent nothing ("failed") or may have ("uncertain").

    Certain only when Gmail answered with a refusal (a 4xx other than a
    timeout), or the request was refused before it reached Gmail (a 4xx
    ``HTTPException`` raised inside ``send_email``, such as missing scopes).
    ``send_email`` wraps every error in a 500, so the original is found in the
    chain. A timeout, a 5xx or anything else may have gone out.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = None
        if isinstance(current, HttpError):
            status = getattr(current.resp, "status", None)
        elif isinstance(current, HTTPException) and current is not error:
            status = current.status_code
        try:
            code = int(status) if status is not None else None
        except TypeError, ValueError:
            code = None
        if code is not None and 400 <= code < 500 and code != 408:
            return "failed"
        current = current.__cause__ or current.__context__
    return "uncertain"


def listed_units(record: dict[str, Any] | None) -> list[str]:
    """The units a saved case (``case.case_record``) listed."""
    return [
        listing.get("unit", "")
        for listing in (record or {}).get("listings", [])
        if listing.get("unit")
    ]


def captures_lead_email(to: str) -> bool:
    """True when an email to ``to`` is captured here instead of sent.

    The booking guard's rule (``guard.may_reach``) on the booking module's
    environment (``settings.current_environment``), so a lead reply and a
    booking notice never disagree about where they are: in production every
    email goes; anywhere else only one to an address on the booking test list.
    """
    return not guard.may_reach(
        [to], environment=current_environment(), test_recipients=read_test_recipients()
    )


def captured_line(to: str) -> str:
    """What a captured reply says in its conversation and the approval result."""
    where = "preview" if current_environment() else "local"
    return f"Captured, not sent ({where}): no email went to {to}."


async def send_reply(
    route: dict[str, str], body: str, *, threading: dict[str, str] | None = None
) -> Delivery:
    """Send an approved reply to the stored route, on the lead's thread.

    Outside production (``captures_lead_email``) Gmail is not called at all and
    the reply is captured; the caller saves it on the conversation.
    """
    if captures_lead_email(route["to"]):
        logfire.info("zillow lead: reply captured, not sent", environment=current_environment())
        return Delivery(captured_line(route["to"]), captured=True)
    if threading is None:
        threading = await _get_threading_headers(
            route["reply_to_message_id"], SHARED_EXTERNAL_EMAIL
        )
    result = await send_thread_email(route, body, threading=threading)
    return Delivery(f"Email sent to {route['to']} (message ID: {result.get('id', 'unknown')}).")


async def send_thread_email(
    route: dict[str, str], body: str, *, threading: dict[str, str]
) -> dict[str, Any]:
    """Send ``body`` to ``route["to"]`` from the shared mailbox with the thread's
    headers, and answer Gmail's result.

    The one Gmail call behind ``send_reply`` and the showing reminder by email
    (``showing_bookings/gmail_thread.py``). ``route`` is always a route stored
    on a lead conversation, never anything typed or written by a lead. Raises
    ``NotProduction``, with nothing sent, for an address ``captures_lead_email``
    captures: both callers check first, so this is the backstop.

    ``body`` is plain text. The Gmail service adds the same words as a very
    plain HTML part, which is the part Zillow puts in the email it sends the
    lead (see the Gmail README).
    """
    if captures_lead_email(route["to"]):
        raise NotProduction("A lead's email goes out only from production; nothing was sent.")
    return await _send_email(
        to=route["to"],
        subject=route["subject"],
        message_text=body,
        sender=GOOGLE_DELEGATION_EMAIL,
        credentials=get_delegated_credentials(
            user_email=SHARED_EXTERNAL_EMAIL, scopes=GMAIL_SCOPES
        ),
        **threading,
    )


async def apply_approval(
    session: AsyncSession,
    *,
    conversation_id: str,
    metadata: dict[str, Any],
    decisions: list[ApprovalDecision],
    approver: str,
) -> dict[str, Any]:
    """Carry out a person's decisions on a lead conversation. No model runs.

    An approved reply is sent to the stored route with the approved words (the
    draft, or the approver's edit); outside production it is captured instead,
    and its result says so. A rejected one is not sent. Marking an
    escalation handled sends nothing. Each decision is recorded in the
    conversation so it is no longer pending, and so approvals can later be read
    as labels: sent unchanged, edited, or rejected. A hand-off to the general
    agent closes what is waiting through here too, as a rejection with its
    reason (``handoff.close``).

    Two approvals of one reply send one email. The conversation's row is locked
    from here until the decisions are saved, so a second approval (two people
    at once, or a double click) waits, then finds nothing pending.
    """
    # Lock the row and re-read it: the caller's session may hold a copy loaded
    # before another request decided this conversation. The lock is released
    # when the save below commits, or when the session ends after an error.
    await session.get(
        AgentConversation, conversation_id, with_for_update=True, populate_existing=True
    )
    messages = await get_conversation_messages(conversation_id, None, session=session)
    if not messages:
        raise ValueError(f"No conversation found with ID: {conversation_id}")
    pending = {
        item["tool_call_id"]: item for item in extract_pending_approval_from_messages(messages)
    }
    route = metadata.get("reply_route")

    returns: list[ToolReturnPart] = []
    results: dict[str, str] = {}
    record: list[dict[str, Any]] = []
    # Cards left pending because the showing they confirm could not be booked.
    held: list[str] = []
    held_lines: list[str] = []
    booking: dict[str, Any] | None = None
    for decision in decisions:
        # Taken out as it is decided, so the same id twice in one request acts once.
        call = pending.pop(decision.tool_call_id, None)
        if call is None:  # already decided, or never existed
            continue
        args = call["args"] or {}
        edited = False
        captured = False
        body = None
        links_fixed = 0
        if call["tool_name"] == SEND_REPLY and decision.approved:
            # Only the words can be changed by an approver; any other key in an
            # override is ignored, and the recipient comes from the stored route.
            written = (decision.override_args or {}).get("body") or args.get("body", "")
            edited = written != args.get("body", "")
            # The lead booked, moved or cancelled after the draft was written: it
            # may offer or confirm a tour that no longer fits. Held either way,
            # edited or not, until approved again with the change shown.
            changed = await _showings_changed(
                conversation_id, metadata, args, datetime.now(UTC), edited=edited
            )
            if changed is not None:
                notes = [SHOWINGS_CHANGED, changed, *([EDIT_NOT_SENT] if edited else [])]
                add_card_notes(messages, notes, decision.tool_call_id)
                held.append(decision.tool_call_id)
                held_lines.append(" ".join(["Not sent.", *notes]))
                continue
            # Every link to a unit's booking page goes out with this thread's own
            # token, so a booking through it is tied to this lead (``reply_links``).
            # Whether the words were edited is decided on what the person wrote.
            body, links_fixed = await reply_links.with_thread_token(
                written, metadata.get("lead_thread_id")
            )
            if not route or not body.strip():
                outcome = "Not sent: this conversation has no stored route or no text."
            elif written.strip() != (args.get("body") or "").strip():
                # Edited words: the booking the draft would make may no longer be
                # what the reply says, so no booking change is applied at all.
                plan = await _plan_booking(conversation_id, metadata)
                delivery = await send_reply(route, body)
                outcome = _with_links_note(delivery.text, links_fixed)
                captured = delivery.captured
                skipped = await _not_applied(conversation_id, plan)
                if skipped is not None:
                    line, booking = skipped
                    outcome = f"{outcome} {line}"
            else:
                # The person approved the change the card stated. If the thread's
                # showings changed since, so that sending now would do something
                # else, the card is held with the new statement (switch on only).
                plan = await _plan_booking(conversation_id, metadata)
                stated = plan.note(_timezone(metadata)) if plan is not None else None
                shown = [
                    note
                    for note in args.get("team_notes") or []
                    if note.startswith(lead_bookings.PLAN_PREFIX)
                ]
                if stated is not None and (not shown or shown[-1] != stated):
                    add_card_notes(
                        messages, [lead_bookings.PLAN_CHANGED, stated], decision.tool_call_id
                    )
                    held.append(decision.tool_call_id)
                    held_lines.append(f"Not sent. {lead_bookings.PLAN_CHANGED} {stated}")
                    booking = {"action": "held_plan_changed", "stated": stated}
                    continue
                # Book what the reply confirms, then send (switch on only).
                prepared = await _prepare_booking(conversation_id, metadata)
                if prepared is not None and prepared.refused:
                    # Not sent: the card stays for a person, with the reason.
                    add_card_notes(messages, [prepared.problem()], decision.tool_call_id)
                    held.append(decision.tool_call_id)
                    held_lines.append(prepared.problem())
                    booking = prepared.record()
                    continue
                try:
                    delivery = await send_reply(route, body)
                except Exception as error:
                    if prepared is not None:
                        # Gmail refused it: the booking goes. Unknown: it stays, marked.
                        await lead_bookings.after_send(
                            prepared, send_result(error), now=datetime.now(UTC)
                        )
                    raise
                outcome = _with_links_note(delivery.text, links_fixed)
                captured = delivery.captured
                if prepared is not None:
                    # A captured reply settles as sent, as capture mode treats a
                    # captured notice: the booking stands, and its held notices
                    # are captured in turn by the booking guard.
                    prepared = await lead_bookings.after_send(
                        prepared, "sent", now=datetime.now(UTC)
                    )
                    booking = prepared.record()
                    outcome = f"{outcome} {prepared.note(_timezone(metadata))}"
        elif call["tool_name"] == SEND_REPLY:
            outcome = f"Not sent. {decision.denial_reason or 'Rejected.'}"
            # A place booked for this reply before it stopped is cancelled (switch on only).
            if await lead_bookings.cancel_unsent(conversation_id, now=datetime.now(UTC)):
                booking = {"action": "cancelled_unsent", "at": datetime.now(UTC).isoformat()}
        else:
            # Nothing is sent either way. The card is the team's task: done when
            # someone says so, or closed with the reason it was closed for.
            outcome = (
                f"Marked handled by {approver}."
                if decision.approved
                else decision.denial_reason or "Dismissed."
            )
        returns.append(
            ToolReturnPart(
                tool_name=call["tool_name"], content=outcome, tool_call_id=decision.tool_call_id
            )
        )
        results[decision.tool_call_id] = outcome
        record.append(
            {
                "tool_name": call["tool_name"],
                "approved": decision.approved,
                "edited": edited,
                "sent_body": body
                if call["tool_name"] == SEND_REPLY and decision.approved
                else None,
                **({"booking_links_fixed": links_fixed} if links_fixed else {}),
                "by": approver,
                "at": datetime.now(UTC).isoformat(),
                # Approved outside production: kept here, never sent (``send_reply``).
                **({"captured": True} if captured else {}),
            }
        )

    if not returns and not held:
        raise ValueError("Nothing is waiting for a decision in this conversation.")

    if returns:
        messages = [
            *messages,
            ModelRequest(parts=list(returns)),
            ModelResponse(parts=[TextPart(content=" ".join(results.values()))]),
        ]
    saved: dict[str, Any] = {"approval": record} if record else {}
    if booking is not None:
        saved["showing_booking"] = booking
    await save_agent_conversation(
        session,
        conversation_id=conversation_id,
        agent_name=AGENT_NAME,
        messages=messages,
        metadata=saved,
    )
    logfire.info("zillow lead: approval applied", conversation_id=conversation_id, record=record)
    if held:
        return {
            "conversation_id": conversation_id,
            "output": " ".join([*results.values(), *held_lines]),
            "pending": extract_pending_approval_from_messages(messages),
            "tool_results": results,
            "status": "pending_approval",
            "decisions": [
                {"tool_call_id": d.tool_call_id, "approved": d.approved}
                for d in decisions
                if d.tool_call_id in results
            ],
        }
    return {
        "conversation_id": conversation_id,
        "output": " ".join(results.values()),
        "pending": [],
        "tool_results": results,
        "status": "completed",
        "decisions": [
            {"tool_call_id": d.tool_call_id, "approved": d.approved}
            for d in decisions
            if d.tool_call_id in results
        ],
    }


# A reply held because the lead's own showings changed after it was drafted.
SHOWINGS_CHANGED = (
    "This lead's showings changed after this reply was drafted, so it may offer or "
    "confirm a tour that no longer fits. Read it again; approve again to send it."
)
SHOWINGS_NOW_PREFIX = "This lead's showings now: "
TOUR_CHANGES = {"confirmed", "rescheduled", "cancelled"}
EDIT_NOT_SENT = "Your edited words were not sent; edit again if you still want them."


async def _showings_changed(
    conversation_id: str,
    metadata: dict[str, Any],
    args: dict[str, Any],
    now: datetime,
    *,
    edited: bool,
) -> str | None:
    """A line with the lead's showings now, when they differ from the draft's case.

    For a reply that changes no tour (it answers a question, or points to the
    booking link), and for any edited reply: the kinds no booking check covers.
    None when they match,
    when the draft's case had no showings section (the booking service was not
    in use), when they cannot be read, and when this
    card already shows the same line: the person has seen the change and
    approved again.
    """
    drafted = (metadata.get("case") or {}).get("own_showings")
    thread_id = metadata.get("lead_thread_id")
    if drafted is None or not thread_id:
        return None
    reply = _stored_reply(metadata)
    if not edited and reply is not None and reply.tour.status in TOUR_CHANGES:
        # Unedited, a reply that books, moves or cancels is checked against the
        # showings when it is applied (``lead_bookings.plan_reply``), with its own
        # hold. Edited words apply no booking change and get no such check.
        return None
    current = await own_showings_now(thread_id, now, apart_from_conversation=conversation_id)
    if current is None:
        return None

    def key(item: OwnShowing) -> tuple[str, datetime, str]:
        return (item.unit.casefold(), item.start, item.status)

    try:
        saved = [OwnShowing.model_validate(item) for item in drafted]
    except ValueError:  # a case saved in another shape: the draft's showings are unknown
        return None
    then = {key(item) for item in saved if item.start > now}
    if then == {key(item) for item in current}:
        return None
    line = SHOWINGS_NOW_PREFIX + _describe_showings(current, _timezone(metadata))
    return None if line in (args.get("team_notes") or []) else line


def _describe_showings(showings: list[OwnShowing], timezone: str) -> str:
    if not showings:
        return "none."
    zone = ZoneInfo(timezone)
    return (
        "; ".join(
            f"{item.unit} {item.start.astimezone(zone):%a %b %-d at %-I:%M %p}, {item.status}"
            for item in showings
        )
        + "."
    )


def _with_links_note(outcome: str, links_fixed: int) -> str:
    return f"{outcome} {LINKS_FIXED}" if links_fixed else outcome


def _timezone(metadata: dict[str, Any]) -> str:
    return (metadata.get("case") or {}).get("timezone") or "America/New_York"


async def _prepare_booking(
    conversation_id: str, metadata: dict[str, Any]
) -> lead_bookings.Prepared | None:
    """Book what an approved reply confirms, from its stored outcome and case."""
    reply = _stored_reply(metadata)
    if reply is None:
        return None
    options = (metadata.get("case") or {}).get("offerable_slots", [])
    slot = next(
        (
            slot
            for item in options
            if item.get("unit") == reply.lead.unit
            and (slot := TourSlot.model_validate(item)).start == reply.tour.start
        ),
        None,
    )
    return await lead_bookings.prepare_reply(
        slot=slot,
        conversation_id=conversation_id,
        thread_id=metadata.get("lead_thread_id") or "",
        lead=reply.lead,
        tour=reply.tour,
        listed_units=listed_units(metadata.get("case")),
        now=datetime.now(UTC),
    )


def _stored_reply(metadata: dict[str, Any]) -> Reply | None:
    """The reply outcome a conversation was saved with; None for any other."""
    stored = metadata.get("outcome") or {}
    if stored.get("action") != "reply":
        return None
    try:
        return Reply.model_validate(stored)
    except ValueError:  # an outcome saved in another shape books nothing
        return None


async def _plan_booking(
    conversation_id: str, metadata: dict[str, Any]
) -> lead_bookings.Plan | None:
    """What sending the stored reply would book, move or cancel. Changes nothing."""
    reply = _stored_reply(metadata)
    if reply is None:
        return None
    return await lead_bookings.plan_reply(
        conversation_id=conversation_id,
        thread_id=metadata.get("lead_thread_id") or "",
        lead=reply.lead,
        tour=reply.tour,
        listed_units=listed_units(metadata.get("case")),
        now=datetime.now(UTC),
    )


async def _not_applied(
    conversation_id: str, plan: lead_bookings.Plan | None
) -> tuple[str, dict[str, Any]] | None:
    """After an edited reply was sent: what was not done, and the record of it.

    No booking change is applied for edited words. A place this conversation
    booked for the draft and never sent (a process stopped after booking) is
    cancelled, as a rejection cancels it: the edited words may not confirm it.
    None when there was nothing to apply (or the switch is off).
    """
    cancelled = await lead_bookings.cancel_unsent(conversation_id, now=datetime.now(UTC))
    if plan is None and not cancelled:
        return None
    action = plan.action if plan is not None else "book"
    line = (
        plan.not_applied()
        if plan is not None
        else lead_bookings.Plan("book", "", None).not_applied()
    )
    return line, {
        "action": "not_applied_edited",
        "not_applied": action,
        "unit": plan.unit if plan is not None else None,
        "start": plan.start.isoformat() if plan is not None and plan.start else None,
        "cancelled_unsent": cancelled,
        "at": datetime.now(UTC).isoformat(),
    }
