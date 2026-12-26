"""
Google tools — Gmail, Calendar, and Drive.

Wraps api/src/google/gmail/service.py, api/src/google/calendar/service.py,
and Google Drive/Docs/Sheets APIs.
All operations delegate as ctx.deps.user_email via service account credentials.
"""

from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from typing import Annotated

import logfire
import pytz
from googleapiclient.errors import HttpError
from pydantic import EmailStr
from pydantic.fields import Field
from pydantic_ai import Agent, ApprovalRequired, FunctionToolset, RunContext
from pydantic_ai.capabilities import Instrumentation
from sernia_mcp.core.errors import ValidationError as RecipientError
from sernia_mcp.core.google.calendar import CalendarReads
from sernia_mcp.core.google.drive import DriveReads
from sernia_mcp.core.google.gmail import GmailDraft, GmailReads, GmailSend
from sernia_mcp.core.google.recipients import all_internal_emails, validate_recipients

from api.src.agent_conversations.delivery import claim_auto_approved_send
from api.src.google.calendar.service import (
    CalendarEventInput,
    get_calendar_service,
)
from api.src.google.calendar.service import (
    create_calendar_event as _create_calendar_event,
)
from api.src.google.calendar.service import (
    delete_calendar_event as _delete_calendar_event,
)
from api.src.google.common.config import INTERNAL_EMAIL_DOMAIN, SHARED_EXTERNAL_EMAIL
from api.src.google.common.service_account_auth import get_delegated_credentials
from api.src.google.gmail.content import (
    _is_zillow_content,
)
from api.src.google.gmail.service import (
    extract_email_body,
    get_email_content,
    get_gmail_service,
)
from api.src.google.gmail.service import (
    save_draft as _save_draft,
)
from api.src.google.gmail.service import (
    send_email as _send_email,
)
from api.src.google.gmail.threading import GMAIL_SCOPES, _get_threading_headers
from api.src.sernia_ai.config import SUB_AGENT_MODEL
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.scheduled_state import drafts
from api.src.sernia_ai.scheduled_state.delivery import HELD, receipt, reserve_automatic
from api.src.sernia_ai.tools.local_mcp import call_tool, require_if_selected
from api.src.utils.openrouter_models import resolve_model

# Reusable annotated type for tools that accept an email account override
UserEmailAccount = Annotated[
    EmailStr | None,
    Field(
        default=None,
        description=(
            "Email address whose mailbox/calendar to use. "
            "Defaults to the current user. Use 'all@serniacapital.com' for the shared account."
        ),
    ),
]

# How an email's body is written. The rule lives here and nowhere else: every
# tool that writes an email takes these two types, so the model reads the same
# wording on each of them.
EmailBodyText = Annotated[
    str,
    Field(
        description=(
            "The whole email as plain text. Required even when body_html is given, "
            "because some mail apps show only this: write the same content, with each "
            "list item or table row on its own line and each link's URL written out."
        ),
    ),
]
EmailBodyHtml = Annotated[
    str,
    Field(
        description=(
            "The same email as HTML. Give it whenever the email has structure: steps "
            "or items to list, the same details for several items (lay those out as a "
            "table), more than one section, or a link shown as link text. Leave it "
            "empty for a note of one or two sentences; the text body is then sent as "
            "written. Write simple HTML (p, ul, ol, table, a, b, with a bold line to "
            "head a section), styled only with inline style attributes and only where "
            "needed, such as table borders and cell padding. No images, no <style> "
            "block, and colour only where it carries meaning. Write only the body's "
            "content, the way an email written in Gmail looks: no <html>, <head>, "
            "<body> or other element around the whole email, and no padding, margin, "
            "width, background, font or colour for the email as a whole; the reader's "
            "mail app sets those."
        ),
    ),
]


# ---------------------------------------------------------------------------
# LLM summarization fallback
# ---------------------------------------------------------------------------

_email_summarizer = Agent(
    resolve_model(SUB_AGENT_MODEL),
    instructions=(
        "You are a concise email summarizer. Given an email body, produce a short "
        "summary that preserves: sender name, key questions or requests, specific "
        "details (addresses, dates, times, amounts), and any action items. "
        "Omit boilerplate, disclaimers, and formatting artifacts. "
        "Keep the summary under 300 words."
    ),
    capabilities=[Instrumentation()],
    name="email_content_summarizer",
)

# Cap input sent to the summarizer to protect Haiku's context
_MAX_SUMMARIZER_INPUT = 30_000


async def _summarize_if_long(content: str, max_chars: int) -> str:
    """Summarize *content* with an LLM if it exceeds *max_chars*.

    Falls back to hard truncation if the LLM call fails.
    """
    if len(content) <= max_chars:
        return content

    try:
        result = await _email_summarizer.run(
            f"Summarize this email content ({len(content)} chars):\n\n"
            f"{content[:_MAX_SUMMARIZER_INPUT]}"
        )
        return f"[Summarized — original {len(content)} chars]:\n{result.output}"
    except Exception:
        logfire.exception("Email summarization failed, falling back to truncation")
        return content[:max_chars] + "\n...[TRUNCATED]"


# ---------------------------------------------------------------------------
# Email core logic — shared by send tools and scheduling tools
# ---------------------------------------------------------------------------


@dataclass
class EmailRouting:
    """Resolved email routing — determines mailbox and approval requirement."""

    is_internal: bool
    send_as_email: str  # mailbox to authenticate as for sending
    sender_display: str  # display "from" address


def email_header_error(to: list[str], subject: str) -> str | None:
    """Apply the same single-address check before all delivery paths."""
    if not to:
        return "Blocked: no recipients provided."
    if "\r" in subject or "\n" in subject:
        return "Blocked: use a single line for the subject."
    try:
        validate_recipients(to)
    except RecipientError as exc:
        return f"Blocked: {exc}"
    return None


def resolve_email_routing(to: list[str], user_email: str) -> EmailRouting:
    """Determine email routing based on recipients.

    All @serniacapital.com → internal (user's mailbox, no approval).
    Any external → external (shared mailbox, requires approval).
    """
    all_internal = all_internal_emails(to, INTERNAL_EMAIL_DOMAIN)
    if all_internal:
        return EmailRouting(
            is_internal=True,
            send_as_email=user_email,
            sender_display=user_email,
        )
    return EmailRouting(
        is_internal=False,
        send_as_email=SHARED_EXTERNAL_EMAIL,
        sender_display=user_email,
    )


def is_auto_approved_reply(
    to: list[str],
    reply_to_message_id: str,
    auto_approved_domains: frozenset[str],
) -> bool:
    """Whether an external email may skip the HITL approval card.

    True only when the run carries an auto-approval scope AND the email
    names a message to reply to AND every recipient is at one of the scoped
    domains (or a subdomain). Anything else — a new thread, a CC to another
    address, a run with no scope — falls back to the approval card.

    This is the cheap, pure half of the check. ``send_email`` additionally
    requires the named message to resolve to real threading headers before it
    skips the card.
    """
    if not auto_approved_domains or not reply_to_message_id.strip() or not to:
        return False

    def _in_scope(address: str) -> bool:
        domain = address.strip().lower().rpartition("@")[2]
        return any(domain == d or domain.endswith(f".{d}") for d in auto_approved_domains)

    return all(_in_scope(addr) for addr in to)


google_toolset = FunctionToolset()


def _export_sheet(conversation_id: str, sheet_name: str | None, rows: list) -> str:
    """Sernia AI alone gets a conversation-scoped CSV with the full range."""
    dataset_info = ""
    if conversation_id:
        from api.src.sernia_ai.tools.data_export import _sanitize_name, write_dataset

        ds_name = _sanitize_name(sheet_name or "sheet")
        try:
            _, rows_written = write_dataset(
                conversation_id, ds_name, headers=rows[0], rows=rows[1:]
            )
            # Build a sample row for context
            sample = rows[1] if len(rows) > 1 else []
            sample_padded = sample + [""] * (len(rows[0]) - len(sample))
            sample_pairs = ", ".join(
                f"{h}={v!r}" for h, v in zip(rows[0][:6], sample_padded[:6], strict=False)
            )
            if len(rows[0]) > 6:
                sample_pairs += ", ..."
            dataset_info = (
                f"[Dataset saved as '{ds_name}' ({rows_written} rows, "
                f'{len(rows[0])} cols). Use load_dataset("{ds_name}") then '
                f"run_sql() for filtering/aggregation.]\n"
                f"[Columns: {', '.join(rows[0])}]\n"
                f"[Sample: {sample_pairs}]\n\n"
            )
        except Exception:
            pass

    return dataset_info


def _drive(ctx: RunContext[SerniaDeps]) -> DriveReads:
    return DriveReads(
        ctx.deps.user_email,
        get_delegated_credentials,
        export=partial(_export_sheet, ctx.deps.conversation_id),
    )


async def _resolve_reply_threading(
    reply_to_message_id: str, routing: EmailRouting, user_email: str
) -> dict:
    """Threading headers for a reply, or ``{}`` when the message can't be found.

    Internal sends look in the user's mailbox. External sends go out from the
    shared mailbox, so that is tried first; the user's own mailbox is the
    fallback, minus ``thread_id`` (it is mailbox-specific and would 404 on the
    shared mailbox — the RFC headers alone still thread the reply).
    """
    if routing.is_internal:
        return await _get_threading_headers(reply_to_message_id, user_email)

    thread_kwargs = await _get_threading_headers(reply_to_message_id, SHARED_EXTERNAL_EMAIL)
    if not thread_kwargs and user_email != SHARED_EXTERNAL_EMAIL:
        logfire.info(
            "reply_to_message_id not found in shared mailbox, trying user account",
            message_id=reply_to_message_id,
            user_email=user_email,
        )
        thread_kwargs = await _get_threading_headers(reply_to_message_id, user_email)
        thread_kwargs.pop("thread_id", None)
    return thread_kwargs


async def _claim_auto_reply(in_reply_to: str, conversation_id: str) -> bool:
    """Whether this run may auto-send its reply to the message ``in_reply_to``.

    At most one automatic reply is ever sent per original message. The run
    that sends it can still crash afterwards and be retried (the Zillow queue
    retries failed runs), and a retried run must not email the lead again —
    so the second attempt is refused here and goes to a human. Any error
    reserving the send is also a refusal. Never raises.
    """
    try:
        claimed = await claim_auto_approved_send(
            in_reply_to, tool_name="send_email", conversation_id=conversation_id
        )
    except Exception:
        logfire.exception("send_email: could not reserve the auto-approved send")
        return False
    if not claimed:
        logfire.warn(
            "send_email: auto-approval denied — this message already got an automatic reply",
            in_reply_to=in_reply_to,
            conversation_id=conversation_id,
        )
    return claimed


@google_toolset.tool
async def send_email(
    ctx: RunContext[SerniaDeps],
    to: list[EmailStr],
    subject: str,
    body: EmailBodyText,
    body_html: EmailBodyHtml = "",
    reply_to_message_id: str = "",
    scheduled_item_key: str = "",
) -> str:
    """Send an email to any recipient.

    Automatically determines routing based on recipients:
    - All @serniacapital.com → sends from your mailbox, no approval needed.
    - Any external recipient → sends from shared mailbox (all@serniacapital.com),
      requires approval.

    Args:
        to: List of recipient email addresses (e.g. ["tenant@gmail.com"]
            or ["emilio@serniacapital.com"]).
        subject: Email subject line.
        reply_to_message_id: Optional Gmail message ID to reply to (threads the email).
    """
    require_if_selected(ctx, "google_send_email")
    logfire.info("send_email called", to=to, subject=subject[:80], html=bool(body_html))

    if error := email_header_error(to, subject):
        return error

    routing = resolve_email_routing(to, ctx.deps.user_email)

    # Conditional approval: external recipients require HITL, unless this is a
    # threaded reply inside an explicitly configured auto-approval scope.
    # The dedicated Zillow Leads Agent has its own delivery path and settings.
    thread_kwargs: dict | None = None
    needs_approval = not routing.is_internal and not ctx.tool_call_approved
    if (
        needs_approval
        and not getattr(ctx.deps, "scheduled_inbox", False)
        and is_auto_approved_reply(to, reply_to_message_id, ctx.deps.auto_approved_reply_domains)
    ):
        # "Threaded reply" has to be a fact, not a claim: a made-up or stale
        # ID, or a failed Gmail lookup, resolves to no headers and the email
        # would go out as a brand-new thread. Resolve it before granting the
        # bypass, and fall back to the approval card when it doesn't resolve.
        thread_kwargs = await _resolve_reply_threading(
            reply_to_message_id, routing, ctx.deps.user_email
        )
        in_reply_to = thread_kwargs.get("in_reply_to")
        if not in_reply_to:
            logfire.warn(
                "send_email: auto-approval denied — reply_to_message_id did not resolve",
                reply_to_message_id=reply_to_message_id,
            )
        elif await _claim_auto_reply(in_reply_to, ctx.deps.conversation_id):
            needs_approval = False
    if needs_approval:
        raise ApprovalRequired()

    if thread_kwargs is None:
        thread_kwargs = (
            await _resolve_reply_threading(reply_to_message_id, routing, ctx.deps.user_email)
            if reply_to_message_id
            else {}
        )

    async def submit(**fields) -> dict:
        credentials = get_delegated_credentials(
            user_email=routing.send_as_email, scopes=GMAIL_SCOPES
        )
        return await _send_email(**fields, credentials=credentials, **thread_kwargs)

    if not await reserve_automatic(ctx, "email", to, scheduled_item_key):
        return HELD
    sent = await call_tool(
        ctx,
        GmailSend(routing.sender_display, submit).google_send_email,
        to=to,
        subject=subject,
        body=body,
        body_html=body_html,
    )
    if sent.message_id:
        await receipt(ctx)
    to_str = ", ".join(addr.strip() for addr in sent.to)
    logfire.info("send_email success", to=to_str, is_internal=routing.is_internal)
    return f"Email sent to {to_str} (message ID: {sent.message_id or 'unknown'})."


async def _find_message_to_reply_to(message_id: str, mailboxes: list[str]) -> tuple[str, dict]:
    """The first of ``mailboxes`` that holds the message, with its threading headers.

    ``("", {})`` when none of them does. A reply draft has to be saved in the
    mailbox that holds the thread: Gmail's thread ID means nothing in another.
    """
    for mailbox in mailboxes:
        headers = await _get_threading_headers(message_id, mailbox, missing_ok=True)
        if headers.get("in_reply_to") and headers.get("thread_id"):
            return mailbox, headers
    return "", {}


@google_toolset.tool
async def save_email_draft(
    ctx: RunContext[SerniaDeps],
    to: list[EmailStr],
    subject: str,
    body: EmailBodyText,
    body_html: EmailBodyHtml = "",
    cc: list[EmailStr] | None = None,
    reply_to_message_id: str = "",
    draft_id: str = "",
    user_email_account: UserEmailAccount = None,
) -> str:
    """Save an email as a draft in Gmail for a person to review and send. Nothing is sent.

    Use this when asked for a draft in Gmail, or when the person wants to send
    the email themselves. A scheduled check needs approval to replace a draft unless
    it last saved that exact version. To send
    the email now, use send_email instead.

    Where the draft is saved:
    - A new email goes to the current user's own Gmail Drafts, unless
      user_email_account names another mailbox.
    - A reply goes into the thread of the message it answers, in the mailbox
      that holds that message.

    Tell the person which mailbox the draft is in and give them the link from
    the result.

    Args:
        to: Recipient email addresses. May be an empty list, to leave the
            recipient for the person to fill in.
        subject: Email subject line. For a reply, use the original subject
            with "Re: " in front, or Gmail will not keep it in the thread.
        cc: Optional Cc email addresses.
        reply_to_message_id: Optional Gmail message ID to reply to (from
            search_emails, read_email or read_email_thread).
        draft_id: Optional draft ID from an earlier save_email_draft result.
            Given, that draft is replaced whole, so pass every field again,
            not only what changed. Use it to revise a draft instead of
            leaving a second one beside it.
    """
    require_if_selected(ctx, "google_save_email_draft")
    user_email = ctx.deps.user_email
    mailbox = str(user_email_account or user_email)
    logfire.info(
        "save_email_draft called",
        to=to,
        subject=subject[:80],
        html=bool(body_html),
        reply=bool(reply_to_message_id),
        replaces=bool(draft_id),
    )

    thread_kwargs: dict = {}
    if reply_to_message_id:
        # The mailbox asked for first, then the two a message is usually read from.
        candidates = list(dict.fromkeys([mailbox, user_email, SHARED_EXTERNAL_EMAIL]))
        mailbox, thread_kwargs = await _find_message_to_reply_to(reply_to_message_id, candidates)
        if not mailbox:
            return (
                f"No draft was saved: message {reply_to_message_id} was not found in "
                f"{' or '.join(candidates)}. Check the message ID, or pass "
                "user_email_account for the mailbox that holds it."
            )

    scheduled = getattr(ctx.deps, "scheduled_inbox", False)
    if scheduled and draft_id and not ctx.tool_call_approved:
        if not await drafts.claim_revision(mailbox, draft_id):
            raise ApprovalRequired()

    async def save(**fields) -> dict:
        credentials = get_delegated_credentials(user_email=mailbox, scopes=GMAIL_SCOPES)
        saved = await _save_draft(**fields, credentials=credentials)
        if scheduled:
            await drafts.remember_version(mailbox, saved)
        return saved

    try:
        draft = await call_tool(
            ctx,
            GmailDraft(mailbox, thread_kwargs, save).google_save_email_draft,
            to=to,
            subject=subject,
            body=body,
            body_html=body_html,
            cc=cc,
            draft_id=draft_id,
        )
    except HttpError as e:
        if draft_id and e.resp.status == 404:
            return (
                f"No draft was saved: draft {draft_id} was not found in {mailbox}. It may "
                "have been sent or deleted, or it is in another mailbox. Call again "
                "without draft_id to save a new draft."
            )
        raise

    logfire.info("save_email_draft success", mailbox=mailbox, draft_id=draft.draft_id)
    return (
        f"Draft {'replaced' if draft.replaced else 'saved'} in {mailbox} "
        f"(draft ID: {draft.draft_id or 'unknown'}). Nothing was sent.\n"
        f"{'It is at the bottom of the thread' if draft.in_thread else 'It is in Drafts'}: {draft.link}"
    )


def _mailbox(account: str) -> GmailReads:
    def service(address: str):
        credentials = get_delegated_credentials(user_email=address, scopes=GMAIL_SCOPES)
        return get_gmail_service(credentials)

    return GmailReads(
        account,
        service,
        get_email_content,
        extract_email_body,
        _is_zillow_content,
        _summarize_if_long,
    )


@google_toolset.tool
async def search_emails(
    ctx: RunContext[SerniaDeps],
    query: str,
    user_email_account: UserEmailAccount = None,
    max_results: int = 10,
) -> str:
    """Search emails using Gmail search syntax.

    Searches across all mail by default (inbox, sent, archived, etc.).
    Use "in:inbox" in the query to restrict to the inbox only.

    Args:
        query: Gmail search query (e.g. "from:john subject:rent", "in:inbox is:unread",
            "in:inbox newer_than:7d", "in:sent to:tenant@gmail.com").
        max_results: Maximum number of results to return (default 10).
    """
    mailbox = _mailbox(user_email_account or ctx.deps.user_email)
    sweep = getattr(ctx.deps, "scheduled_sweep", None) if ctx else None
    window = sweep.search(mailbox.mailbox, query) if sweep else None
    if not window:
        return await call_tool(
            ctx, mailbox.google_search_emails, query=query, max_results=max_results
        )
    covered = []
    scan = replace(mailbox, on_search=covered.append)
    result = await call_tool(
        ctx, scan.google_search_emails, query=window, max_results=max(50, max_results)
    )
    if covered == [True]:
        sweep.mail.add(query)
        return result
    return "Partial search. Increase max_results before relying on this scan.\n" + result


@google_toolset.tool
async def read_email(
    ctx: RunContext[SerniaDeps],
    message_id: str,
    user_email_account: UserEmailAccount = None,
) -> str:
    """Read the full content of an email by its Gmail message ID.

    Returns headers (From, To, Date, Subject, Message ID, Thread ID) plus the
    email body.  Use Message ID with send_email's reply_to_message_id to reply.
    Use Thread ID with read_email_thread to see the full conversation.

    Args:
        message_id: The Gmail message ID (returned by search_emails).
    """
    mailbox = _mailbox(user_email_account or ctx.deps.user_email)
    return await call_tool(ctx, mailbox.google_read_email, message_id=message_id)


@google_toolset.tool
async def read_email_thread(
    ctx: RunContext[SerniaDeps],
    thread_id: str,
    user_email_account: UserEmailAccount = None,
) -> str:
    """Read all messages in an email thread, in chronological order.

    Use this to understand the full back-and-forth of a conversation.
    The thread_id is returned by search_emails and read_email.
    Quoted replies are stripped and Zillow boilerplate is removed for clarity.
    Long messages are summarized instead of truncated so no content is lost.

    Each message header includes a Message ID you can pass to send_email's
    reply_to_message_id to reply to a specific message in the thread.

    Args:
        thread_id: The Gmail thread ID.
    """
    mailbox = _mailbox(user_email_account or ctx.deps.user_email)
    return await call_tool(ctx, mailbox.google_read_email_thread, thread_id=thread_id)


@google_toolset.tool
async def list_calendar_events(
    ctx: RunContext[SerniaDeps],
    days_ahead: int = 7,
    days_behind: int = 0,
    user_email_account: UserEmailAccount = None,
) -> str:
    """List calendar events around the current date.

    Always includes all events for the current day (today). Use days_behind
    to also look at past days (e.g. days_behind=7 to see the last week).

    Args:
        days_ahead: Number of days ahead to look (default 7).
        days_behind: Number of days in the past to include (default 0, today only).
    """
    account = user_email_account or ctx.deps.user_email
    calendar = CalendarReads(
        service=lambda: get_calendar_service(user_email=account),
        clock=lambda: datetime.now(tz=pytz.timezone("US/Eastern")),
    )
    return await call_tool(
        ctx, calendar.google_list_calendar_events, days_ahead=days_ahead, days_behind=days_behind
    )


def _has_external_attendee(attendees: list) -> bool:
    """True if any attendee email is outside the internal email domain."""
    for a in attendees or []:
        # Calendar API returns dicts; CalendarAttendee inputs expose `.email`.
        email = a.get("email") if isinstance(a, dict) else getattr(a, "email", None)
        if not email or not all_internal_emails([email], INTERNAL_EMAIL_DOMAIN):
            return True
    return False


@google_toolset.tool
async def create_calendar_event(
    ctx: RunContext[SerniaDeps],
    event: CalendarEventInput,
) -> str:
    """Create a Google Calendar event. Requires approval if any attendee is external.

    Always include all attendees explicitly — no one is auto-added.
    Reminders default to push (popup) 1 day before + 1 hour before (never email).
    Default timezone is US/Eastern.
    """
    if _has_external_attendee(event.attendees) and not ctx.tool_call_approved:
        raise ApprovalRequired()

    # Use the shared mailbox as organizer so attendees receive email invites
    service = await get_calendar_service(user_email=SHARED_EXTERNAL_EMAIL)

    result = await _create_calendar_event(
        service, event, organizer_email=SHARED_EXTERNAL_EMAIL, overwrite=False
    )
    event_link = result.get("htmlLink", "")
    return f"Calendar event created or already present: {event.summary}\nLink: {event_link}"


@google_toolset.tool
async def delete_calendar_event_tool(
    ctx: RunContext[SerniaDeps],
    event_id: str,
) -> str:
    """Delete a Google Calendar event. Requires approval if the event has external attendees.

    Args:
        event_id: The Google Calendar event ID to delete.
    """
    service = await get_calendar_service(user_email=SHARED_EXTERNAL_EMAIL)

    # Fetch the event so we can decide whether HITL approval applies. Internal-only
    # events delete without prompting; anything with an external attendee pauses
    # for approval so we don't silently un-invite a tenant or lead.
    existing = service.events().get(calendarId="primary", eventId=event_id).execute()
    if _has_external_attendee(existing.get("attendees", [])) and not ctx.tool_call_approved:
        raise ApprovalRequired()

    await _delete_calendar_event(service, event_id)
    return f"Calendar event {event_id} deleted."


# =============================================================================
# Google Drive
# =============================================================================


@google_toolset.tool
async def search_drive(
    ctx: RunContext[SerniaDeps],
    query: str,
    max_results: int = 20,
) -> str:
    """Search Google Drive for files and folders.

    Args:
        query: Search text. Matches file names and content.
        max_results: Maximum number of results to return (default 10).
    """
    return await call_tool(
        ctx, _drive(ctx).google_search_drive, query=query, max_results=max_results
    )


@google_toolset.tool
async def read_google_doc(
    ctx: RunContext[SerniaDeps],
    file_id: str,
) -> str:
    """Read the text content of a Google Doc.

    Args:
        file_id: The Google Drive file ID (returned by search_drive).
    """
    return await call_tool(ctx, _drive(ctx).google_read_doc, file_id=file_id)


@google_toolset.tool
async def read_google_sheet(
    ctx: RunContext[SerniaDeps],
    file_id: str,
    sheet_name: str | None = None,
    range: str | None = None,
) -> str:
    """Read data from a Google Sheet.

    Args:
        file_id: The Google Drive file ID (returned by search_drive).
        sheet_name: Optional sheet/tab name (defaults to first sheet).
        range: Optional A1 range (e.g. "A1:D20"). Without it, reads the full tab
            if its grid fits 50,000 rows and 1,000,000 cells. Each read must fit
            8 MiB. If too large, request smaller ranges.
    """
    return await call_tool(
        ctx, _drive(ctx).google_read_sheet, file_id=file_id, sheet_name=sheet_name, range=range
    )


@google_toolset.tool
async def read_drive_pdf(
    ctx: RunContext[SerniaDeps],
    file_id: str,
) -> str:
    """Read text from a Drive PDF up to 25 MiB, or a Google Doc.
    PDF extraction stops at 100 pages or 8,000 characters. No OCR.

    Args:
        file_id: The Google Drive file ID (returned by search_drive).
    """
    return await call_tool(ctx, _drive(ctx).google_read_pdf, file_id=file_id)
