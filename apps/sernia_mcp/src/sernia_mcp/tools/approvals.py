"""Approve / Reject cards for actions that reach people outside the team or cannot be undone.

Messages to verified team recipients return a receipt immediately. Only
external messages use a card, including emails with a mixed audience.

How a card works:

  1. The model calls an entry tool (``quo_send_sms``). The tool checks the
     request, stores it under a random single-use id, and
     answers with a card. Nothing has been sent.
  2. The person clicks Approve or Reject. The card calls a confirm tool
     (``_confirm_send_sms``) with that id and the decision.
  3. The confirm tool claims the request and carries out
     the decision, once.

What keeps the model away from the confirm tools is the client. They are
marked ``visibility: ["app"]``, and a client that implements MCP Apps shows
such a tool to the card and never to the model. A client can only forward a
card's call to a tool it was given in ``tools/list``, so the confirm tools
have to be listed. They are listed for the clients that declare the MCP Apps
extension, which is how a client says it draws cards and honours that
marking. Every other client is not told they exist. When a card is needed
the entry tools refuse it before anything is queued, because nobody could click.

A confirm tool does nothing without a request an entry tool queued: it needs
that request's random id, which only the card holds, and the same signed-in
user who asked. So a call to one is not checked against the client again. The
click a client forwards for a card is trusted to be that client's, and a
client that did not say so on that one call must not lose the click.

This is a client's promise plus this server's checks (single use, expiry,
the same signed-in user). It is not proof of a click: a client that declares
the extension and then hands the confirm tools to its model could approve its
own request. Anything that must hold against that needs an approval outside
the chat.

The check reads what the client declared on the request itself, which the
2026-07-28 protocol carries on every request. This service is stateless, so
an older client, which declares only once when it connects, is treated as one
that cannot show a card.

From the FastMCP 4 upgrade until this was fixed, the confirm tools were kept
out of ``tools/list`` for every client. That also hid them from the client
that had to forward the click, so no Approve reached this server. A test now
asserts that every button on a card calls a listed tool.

The API host persists pending requests across restarts. The standalone
fallback keeps them in memory. Both refuse expired requests.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Awaitable, Sequence

import logfire
from fastmcp import FastMCPApp
from fastmcp.apps.config import UI_EXTENSION_ID
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token, get_context
from fastmcp.tools import Tool
from prefab_ui import PrefabApp
from prefab_ui.actions import SetState, ShowToast
from prefab_ui.actions.mcp import CallTool
from prefab_ui.components import (
    Button,
    Card,
    CardContent,
    CardFooter,
    CardHeader,
    CardTitle,
    Column,
    Heading,
    Row,
    Text,
)
from prefab_ui.rx import Rx

from sernia_mcp import persistence
from sernia_mcp.clients.quo import invalidate_contact_cache
from sernia_mcp.config import INTERNAL_EMAIL_DOMAIN, QUO_INTERNAL_COMPANY, local_auth_bypass_enabled
from sernia_mcp.core.errors import CoreError, NotFoundError, ValidationError
from sernia_mcp.core.google.gmail import send_email_core
from sernia_mcp.core.google.recipients import all_internal_emails, validate_recipients
from sernia_mcp.core.quo import tasks
from sernia_mcp.core.quo.contact_writes import (
    CustomField,
    Email,
    NewContact,
    PhoneNumber,
    create_contact_core,
)
from sernia_mcp.core.quo.send_sms import (
    SMS_SPLIT_THRESHOLD,
    resolve_group_sms_routing_core,
    resolve_sms_routing_core,
    send_group_sms_core,
    send_sms_core,
)
from sernia_mcp.core.types import SmsResult
from sernia_mcp.identity import resolve_user_email_for_request
from sernia_mcp.tools.quo import task_client

# Requests waiting for a decision, by id. Each is taken out when decided.
_PENDING: dict[str, dict] = {}
_PENDING_TTL_SECONDS = 600  # 10 minutes


def client_draws_cards() -> bool:
    """Whether the client behind this request declared the MCP Apps extension."""
    try:
        return get_context().client_supports_extension(UI_EXTENSION_ID)
    except RuntimeError:  # not inside a request
        return False


def _is_app_only(tool: Tool) -> bool:
    ui = (tool.meta or {}).get("ui", {})
    return ui.get("visibility") == ["app"]


class ApprovalApp(FastMCPApp):
    """List the confirm tools only for clients that draw cards.

    FastMCP lists app-only tools for every client and leaves hiding them from
    the model to the client. A client that never heard of MCP Apps would hand
    them to its model as ordinary tools, so for those clients they are left
    out of the listing.
    """

    async def _list_tools(self) -> Sequence[Tool]:
        tools = await super()._list_tools()
        draws = client_draws_cards()
        logfire.debug("approval cards: client draws cards = {draws}", draws=draws)
        return tools if draws else [tool for tool in tools if not _is_app_only(tool)]


approvals_app = ApprovalApp("sernia_approvals")


def _require_cards(doing: str) -> None:
    """Refuse an entry tool for a client that cannot show its card."""
    if not client_draws_cards():
        raise ToolError(
            f"{doing} needs a person to click Approve on a card, and this client cannot "
            "show one. Nothing was queued. Ask the person to do it from Claude on the web, "
            "desktop or phone, or through Sernia AI in the team app."
        )


def _signed_in_user() -> str:
    """Check caller identity, binding durable cards to the Clerk account and email."""
    token = get_access_token()
    if token is None and persistence.approval_store is None and local_auth_bypass_enabled():
        return "local"
    claims = (token.claims or {}) if token else {}
    email = claims.get("email")
    if isinstance(email, str) and email.strip():
        address = email.strip().lower()
        if persistence.approval_store is None:
            return address
        subject = claims.get("sub")
        if isinstance(subject, str) and subject.strip():
            return f"{subject}:{address}"
    raise ToolError("Sign in to send messages or use approvals.")


async def _queue(kind: str, **request: object) -> str:
    """Keep a request, under the user who asked, until they decide it. Returns its single-use id."""
    pending_id = uuid.uuid4().hex
    record = {
        "type": kind,
        "owner": _signed_in_user(),
        "created_at": time.time(),
        **request,
    }
    if persistence.approval_store is None:
        _PENDING[pending_id] = record
    else:
        try:
            await persistence.approval_store.put(pending_id, record, ttl=_PENDING_TTL_SECONDS)
        except Exception as error:
            logfire.error("Approval storage write failed ({error})", error=type(error).__name__)
            raise ToolError("Could not save the approval request. Try again later.") from None
    return pending_id


async def _take(pending_id: str, kind: str, what: str) -> dict:
    """The request a decision is for, taken out so it is decided once.

    Raises when there is none for this user to decide: unknown, decided
    already, another user's (left in place for its owner), or expired.
    """
    owner = _signed_in_user()
    if persistence.approval_store is None:
        record = _PENDING.get(pending_id)
        if record and record["type"] == kind and record["owner"] == owner:
            del _PENDING[pending_id]
    else:
        try:
            record = await persistence.approval_store.take(pending_id, kind=kind, owner=owner)
        except persistence.ApprovalNotOwned:
            raise ToolError(f"This {what} was requested by another user.") from None
        except persistence.ApprovalExpired:
            raise ToolError(f"This {what} expired. Ask for a new card.") from None
        except Exception as error:
            logfire.error("Approval storage claim failed ({error})", error=type(error).__name__)
            raise ToolError("Could not verify the approval. No action taken.") from None
    if not record or record["type"] != kind:
        raise ToolError(f"This {what} is unknown or already decided. Ask for a new card.")
    if record["owner"] != owner:
        raise ToolError(f"This {what} was requested by another user.")
    age = time.time() - record["created_at"]
    if age > _PENDING_TTL_SECONDS:
        raise ToolError(
            f"This {what} expired ({int(age)}s old; a card lasts {_PENDING_TTL_SECONDS}s). "
            "Ask for a new card."
        )
    return record


def _decision_buttons(
    confirm_tool: str,
    pending_id: str,
    *,
    approve: str,
    done: str,
    failed: str,
    approve_variant: str = "success",
    reject: str = "Reject",
    reject_variant: str = "destructive",
    rejected: str = "Cancelled",
) -> None:
    """The two buttons of a card. Call inside its ``CardFooter``.

    A click disables both buttons, then calls the confirm tool. The toast
    reports what came back: ``done`` only when the confirm tool returned, and
    ``failed`` with the reason under it when it raised or the call did not
    arrive. ``failed`` must hold whether or not anything went out, since a
    long text can fail after its first part. ``rejected`` is the toast for the
    other button; a card that asks to cancel something says there what was
    kept, since "Cancelled" would read as the opposite.

    The reason is a toast description of its own. Prefab fills ``$error`` only
    in a string that is nothing but that template; mixed into other words it
    comes out empty.
    """

    def click(decision: str, toast: ShowToast) -> list:
        return [
            SetState("decided", True),
            CallTool(
                confirm_tool,
                arguments={"pending_id": pending_id, "decision": decision},
                on_success=toast,
                on_error=ShowToast(failed, description="{{ $error }}", variant="error"),
            ),
        ]

    with Row(gap=2):
        Button(
            approve,
            variant=approve_variant,
            on_click=click("approve", ShowToast(done, variant="success")),
            disabled=Rx("decided"),
        )
        Button(
            reject,
            variant=reject_variant,
            on_click=click("reject", ShowToast(rejected, variant="warning")),
            disabled=Rx("decided"),
        )


# -----------------------------------------------------------------------------
# SMS
# -----------------------------------------------------------------------------


@approvals_app.ui()
async def quo_send_sms(to_phone: str | list[str], message: str) -> PrefabApp | str:
    """Send an SMS to one Quo contact, or a GROUP text to 2-10 contacts.

    Sends immediately when Quo verifies every recipient as internal. The
    receipt means the text was sent. External texts require the user to
    click Approve on a card. Clients without cards can send internally only.

    **Group texts**: pass a list of 2-10 phone numbers to start ONE shared
    thread — all recipients see the message and each other's replies (and
    each other's phone numbers). Deterministic gates that approval cannot
    override: every number must be a Quo contact, internal team members and
    external contacts can NEVER be mixed in one group, and tenants from
    DIFFERENT units are always blocked from sharing a group thread
    (roommates in the same unit are fine). To message multiple people
    SEPARATELY (private 1:1 threads), call this tool once per recipient
    instead.

    Args:
        to_phone: Recipient phone in E.164 format (e.g. "+14155550100"),
            or a list of 2-10 numbers for a group text (one shared thread).
        message: SMS body (max 1000 chars; auto-split above 500).
    """
    _signed_in_user()
    if isinstance(to_phone, list) and len(to_phone) == 1:
        to_phone = to_phone[0]

    if not message.strip():
        raise ToolError("message is empty")
    if len(message) > 1000:
        raise ToolError(f"message is {len(message)} chars, max 1000")

    if isinstance(to_phone, list):
        try:
            group = await resolve_group_sms_routing_core(to_phone)
        except (NotFoundError, ValidationError) as e:
            raise ToolError(str(e)) from e
        except CoreError as e:
            raise ToolError(f"quo_send_sms failed: {e}") from e
        if group.all_internal:
            return await _deliver_sms(
                send_group_sms_core(group.phones, message, routing=group), message, group=True
            )
        _require_cards("Sending a text")
        pending_id = await _queue(
            "sms",
            group=True,
            to_phones=group.phones,
            message=message,
            contact_name=", ".join(group.recipient_names),
            reviewed_route=group.model_dump(mode="json"),
        )
        title = f"Send GROUP SMS to {len(group.phones)} recipients?"
        recipients = ", ".join(
            f"{name} ({phone})"
            for name, phone in zip(group.recipient_names, group.phones, strict=True)
        )
        to_line = f"**To (one shared thread):** {recipients}"
        line_name, done = group.line_name, "Group SMS sent"
    else:
        try:
            routing = await resolve_sms_routing_core(to_phone)
        except NotFoundError as e:
            raise ToolError(str(e)) from e
        except CoreError as e:
            raise ToolError(f"quo_send_sms failed: {e}") from e
        if routing.is_internal:
            return await _deliver_sms(send_sms_core(to_phone, message, routing=routing), message)
        _require_cards("Sending a text")
        pending_id = await _queue(
            "sms",
            to_phone=to_phone,
            message=message,
            contact_name=routing.contact_name,
            is_internal=routing.is_internal,
            reviewed_route=routing.model_dump(mode="json"),
        )
        title = f"Send SMS to {routing.contact_name or to_phone}?"
        to_line = f"**To:** {routing.contact_name or '(no name)'} — {to_phone}"
        line_name, done = routing.line_name, "SMS sent"

    with Card(css_class="max-w-xl") as view:
        with CardHeader():
            CardTitle(title)
        with CardContent():
            with Column(gap=3):
                Text(to_line)
                Text(f"**Routing:** EXTERNAL line ({line_name})")
                Heading("Message", level=4)
                Text(message)
        with CardFooter():
            _decision_buttons(
                "_confirm_send_sms",
                pending_id,
                approve="Approve & Send",
                done=done,
                failed="The send did not complete",
            )
    return PrefabApp(view=view, state={"decided": False})


@approvals_app.tool()
async def _confirm_send_sms(pending_id: str, decision: str) -> str:
    """Called only by the SMS card's buttons. Raises unless the decision was carried out."""
    request = await _take(pending_id, "sms", "text message")
    is_group = request.get("group", False)
    recipient = request.get("contact_name") or (
        ", ".join(request["to_phones"]) if is_group else request["to_phone"]
    )
    if decision != "approve":
        return f"Cancelled SMS to {recipient} (decision={decision!r})."
    try:
        # Bind the reviewed name, line, membership and contact to this decision.
        # Pre-deployment cards lack this snapshot and still re-resolve as before.
        route = request.get("reviewed_route")
        # Out-of-band contact edits can change the team line or dissolve a
        # group while its review card is open. Bypass the five-minute cache.
        invalidate_contact_cache()
        if is_group:
            phones = request["to_phones"]
            if route:
                current = await resolve_group_sms_routing_core(phones)
                if current.model_dump(mode="json") != route:
                    raise ToolError("The SMS group or line changed. Review a new card.")
                delivery = send_group_sms_core(phones, request["message"], routing=current)
            else:
                delivery = send_group_sms_core(phones, request["message"])
        else:
            phone = request["to_phone"]
            if route:
                single = await resolve_sms_routing_core(phone)
                if single.model_dump(mode="json") != route:
                    raise ToolError("The SMS contact or line changed. Review a new card.")
                delivery = send_sms_core(phone, request["message"], routing=single)
            else:
                delivery = send_sms_core(phone, request["message"])
    except CoreError as e:
        raise ToolError(f"The send failed: {e}") from e
    return await _deliver_sms(delivery, request["message"], group=is_group)


async def _deliver_sms(delivery: Awaitable[SmsResult], message: str, *, group: bool = False) -> str:
    """Send once and return the same receipt for internal and approved external texts."""
    try:
        result = await delivery
    except CoreError as e:
        # A long text goes out in parts, and the parts before the one that
        # failed were delivered. Say so, or a second try sends them twice.
        in_parts = len(message) > SMS_SPLIT_THRESHOLD
        raise ToolError(
            f"The send failed: {e}"
            + (
                " This text goes out in parts, and any part before the one named was sent. "
                "Read the thread before sending again."
                if in_parts
                else ""
            )
        ) from e
    kind = "Group SMS (one shared thread)" if group else "SMS"
    return (
        f"{kind} sent to {result.contact_name or result.to_phone} via {result.line_name} "
        f"({result.parts_sent} part{'s' if result.parts_sent != 1 else ''})."
    )


# -----------------------------------------------------------------------------
# Email
# -----------------------------------------------------------------------------


@approvals_app.ui()
async def google_send_email(to: list[str], subject: str, body: str) -> PrefabApp | str:
    """Send an email (internal or external recipients).

    Sends immediately if every recipient is at the internal domain. The
    receipt means the email was sent. Any external recipient requires the
    user to click Approve on a card. Clients without cards can send internally only.

    Args:
        to: One bare email address per list entry, without names or angle brackets.
        subject: Email subject.
        body: Plain-text body.
    """
    if not to:
        raise ToolError("to[] is empty")
    if "\r" in subject or "\n" in subject:
        raise ToolError("Email subject must be a single line.")
    try:
        validate_recipients(to)
    except ValidationError as e:
        raise ToolError(str(e)) from e

    if all_internal_emails(to, INTERNAL_EMAIL_DOMAIN):
        _signed_in_user()
        return await _deliver_email(to, subject, body)

    _require_cards("Sending an email")
    pending_id = await _queue("email", to=list(to), subject=subject, body=body, all_internal=False)

    with Card(css_class="max-w-xl") as view:
        with CardHeader():
            CardTitle(f"Send email: {subject}")
        with CardContent():
            with Column(gap=3):
                Text(f"**To:** {', '.join(to)}")
                Text("**Routing:** EXTERNAL")
                Heading("Body", level=4)
                Text(body)
        with CardFooter():
            _decision_buttons(
                "_confirm_send_email",
                pending_id,
                approve="Approve & Send",
                done="Email sent",
                failed="The send did not complete",
            )
    return PrefabApp(view=view, state={"decided": False})


@approvals_app.tool()
async def _confirm_send_email(pending_id: str, decision: str) -> str:
    """Called only by the email card's buttons. Raises unless the decision was carried out."""
    request = await _take(pending_id, "email", "email")
    if decision != "approve":
        return f"Cancelled email {request['subject']!r} (decision={decision!r})."
    return await _deliver_email(request["to"], request["subject"], request["body"])


async def _deliver_email(to: list[str], subject: str, body: str) -> str:
    try:
        result = await send_email_core(
            to=to,
            subject=subject,
            body=body,
            user_email=resolve_user_email_for_request(),
        )
    except CoreError as e:
        raise ToolError(f"The send failed: {e}") from e
    if not result.message_id:
        raise ToolError("Gmail did not confirm the send. Check Sent before sending again.")
    return f"Email sent to {', '.join(result.to)} (message_id={result.message_id})."


# -----------------------------------------------------------------------------
# Quo task deletion
# -----------------------------------------------------------------------------


@approvals_app.ui()
async def quo_delete_task(task_id: tasks.TaskId) -> PrefabApp:
    """Request approval to delete a Quo task. The card shows its current title and TK ID."""
    _require_cards("Deleting a Quo task")
    _signed_in_user()  # refused before the task is looked up
    async with task_client() as client:
        task = await tasks.get_task(client, task_id)
    pending_id = await _queue("quo_delete_task", task_id=task_id)
    with Card(css_class="max-w-xl") as view:
        with CardHeader():
            CardTitle("Delete this Quo task?")
        with CardContent():
            with Column(gap=2):
                Text(task.get("title") or "(Untitled task)")
                Text(task_id)
        with CardFooter():
            _decision_buttons(
                "_confirm_delete_quo_task",
                pending_id,
                approve="Delete task",
                approve_variant="destructive",
                done="Task deleted",
                failed="The deletion was not confirmed",
                reject="Cancel",
                reject_variant="secondary",
            )
    return PrefabApp(view=view, state={"decided": False})


@approvals_app.tool()
async def _confirm_delete_quo_task(pending_id: str, decision: str) -> str:
    """Called only by the deletion card's buttons. Applies the decision once."""
    request = await _take(pending_id, "quo_delete_task", "task deletion")
    if decision != "approve":
        return "Quo task deletion cancelled."
    async with task_client() as client:
        return await tasks.TaskTools(client).quo_delete_task(request["task_id"])


@approvals_app.ui()
async def quo_create_contact(
    first_name: str,
    last_name: str,
    company: str | None = None,
    role: str | None = None,
    phone_numbers: list[PhoneNumber] | None = None,
    emails: list[Email] | None = None,
    tags: list[str] | None = None,
    custom_fields: list[CustomField] | None = None,
) -> PrefabApp | str:
    """Create a new Quo (OpenPhone) contact.

    Use the actual company. Creating a team contact requires a person's
    approval because its numbers may gain access to Sernia AI by SMS.

    Args:
        first_name: Contact's first name.
        last_name: Contact's last name.
        company: Company name (e.g. "Sernia Capital LLC").
        role: Role or type (e.g. "Tenant", "Lead", "Vendor").
        phone_numbers: Phone numbers. Each entry is ``{name, value}`` with
            ``value`` in E.164 (e.g. ``"+14125551234"``). Default name is
            ``"Phone Number"``.
        emails: Email addresses. Each entry is ``{name, value}``.
        tags: Tags to apply (multi-select; e.g. ``["Insurance", "Vendor"]``).
        custom_fields: Additional custom fields as ``{key, value}`` entries.
            ``key`` is the 24-char hex Quo custom-field ID.
    """
    contact = NewContact(
        first_name=first_name,
        last_name=last_name,
        company=company,
        role=role,
        phone_numbers=phone_numbers,
        emails=emails,
        tags=tags,
        custom_fields=custom_fields,
    )
    # Custom fields require a value key even if that value is explicitly null.
    fields = {k: v for k, v in contact.model_dump(mode="json").items() if v is not None}
    if not contact.needs_review(QUO_INTERNAL_COMPANY):
        try:
            return await create_contact_core(**fields)
        except CoreError as error:
            raise ToolError(f"quo_create_contact failed: {error}") from error

    _require_cards("Creating an internal contact")
    pending_id = await _queue("quo_create_contact", contact=fields)
    with Card(css_class="max-w-xl") as view:
        with CardHeader():
            CardTitle("Add an internal Quo contact?")
        with CardContent():
            with Column(gap=2):
                Text("These numbers may gain access to Sernia AI by SMS. Verify every number.")
                Text(f"{first_name} {last_name}")
                Text(company or "")
                for phone in contact.phone_numbers or []:
                    Text(phone.value)
                for email in contact.emails or []:
                    Text(email.value)
                details = {k: fields[k] for k in ("role", "tags", "custom_fields") if k in fields}
                if details:
                    Text(json.dumps(details, ensure_ascii=False))
        with CardFooter():
            _decision_buttons(
                "_confirm_create_quo_contact",
                pending_id,
                approve="Add internal contact",
                done="Contact created",
                failed="Contact creation was not confirmed",
            )
    return PrefabApp(view=view, state={"decided": False})


@approvals_app.tool()
async def _confirm_create_quo_contact(pending_id: str, decision: str) -> str:
    """Create the exact internal contact that the same person approved on the card."""
    request = await _take(pending_id, "quo_create_contact", "internal contact")
    if decision != "approve":
        return "Cancelled internal contact creation."
    contact = NewContact.model_validate(request["contact"])
    try:
        return await create_contact_core(**contact.model_dump(), approved=True)
    except CoreError as error:
        raise ToolError(f"Contact creation failed: {error}") from error
