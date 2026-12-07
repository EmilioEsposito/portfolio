"""Gmail search / read / draft / send via Google domain-wide delegation."""

from __future__ import annotations

import asyncio
from urllib.parse import quote

from googleapiclient.errors import HttpError

from sernia_mcp.clients.gmail import (
    GMAIL_SCOPES,
    extract_body,
    get_gmail_service,
    get_message,
    get_threading_headers,
    save_draft_via_service,
    send_email_via_service,
)
from sernia_mcp.clients.google_auth import get_delegated_credentials
from sernia_mcp.core.errors import ExternalServiceError, NotFoundError
from sernia_mcp.core.types import EmailDraftResult, EmailSendResult


async def search_emails_core(
    query: str,
    *,
    user_email: str,
    max_results: int = 10,
) -> str:
    """Search Gmail using full Gmail search syntax.

    Args:
        query: Gmail query (e.g. ``from:john subject:rent``, ``in:inbox is:unread``).
        user_email: Workspace user to impersonate.
        max_results: Max messages to return.
    """
    creds = get_delegated_credentials(user_email=user_email, scopes=GMAIL_SCOPES)
    service = get_gmail_service(creds)

    results = (
        service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    )
    messages = results.get("messages", [])
    if not messages:
        return f"No emails found for query: {query}"

    lines: list[str] = []
    for msg_ref in messages:
        msg = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=msg_ref["id"],
                format="metadata",
                metadataHeaders=["Subject", "From", "Date"],
            )
            .execute()
        )
        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        lines.append(
            f"[{headers.get('date', '?')}] From: {headers.get('from', '?')}\n"
            f"  Subject: {headers.get('subject', '(no subject)')}\n"
            f"  Snippet: {msg.get('snippet', '')}\n"
            f"  ID: {msg_ref['id']}  Thread: {msg_ref.get('threadId', '?')}"
        )
    return "\n\n".join(lines)


async def read_email_core(message_id: str, *, user_email: str) -> str:
    """Read a full email by ID."""
    creds = get_delegated_credentials(user_email=user_email, scopes=GMAIL_SCOPES)
    service = get_gmail_service(creds)
    message = get_message(service, message_id)
    if not message:
        return f"Email {message_id} not found (may have been deleted)."

    headers = {h["name"].lower(): h["value"] for h in message.get("payload", {}).get("headers", [])}
    body = extract_body(message)
    content = body.get("text") or body.get("html") or "(no body)"
    thread_id = message.get("threadId", "?")

    return (
        f"From: {headers.get('from', '?')}\n"
        f"To: {headers.get('to', '?')}\n"
        f"Date: {headers.get('date', '?')}\n"
        f"Subject: {headers.get('subject', '(no subject)')}\n"
        f"Message ID: {message_id}\n"
        f"Thread ID: {thread_id}\n\n"
        f"{content}"
    )


async def read_email_thread_core(thread_id: str, *, user_email: str) -> str:
    """Read all messages in a Gmail thread, in chronological order.

    Pipeline per message: HTML → markdown (if HTML-only) → Zillow
    boilerplate stripping (when applicable) → 3+-line quoted-reply
    collapsing → 3000-char hard truncate. Total thread output is hard
    capped at 15000 chars.

    Each message is rendered with From / To / Date / Subject / Message ID
    so callers can chain a reply with ``send_email_core(reply_to_message_id=...)``.

    Note on simplifications vs sernia_ai: when oversized, sernia_ai calls
    a Haiku-based summarizer; the MCP server has no LLM dep, so we
    hard-truncate. The cleanup pipeline (HTML / Zillow / quoted-replies)
    is identical to sernia_ai's.
    """
    from sernia_mcp.core.google._email_cleanup import (
        clean_zillow_email,
        html_to_markdown,
        is_zillow_content,
        strip_quoted_replies,
    )

    creds = get_delegated_credentials(user_email=user_email, scopes=GMAIL_SCOPES)
    service = get_gmail_service(creds)

    try:
        thread = service.users().threads().get(userId="me", id=thread_id, format="full").execute()
    except HttpError as e:
        if e.resp.status == 404:
            return (
                f"Thread {thread_id} not found in {user_email}. "
                "Thread IDs are mailbox-specific — try a different user_email_account."
            )
        raise

    messages = thread.get("messages", [])
    if not messages:
        return f"Thread {thread_id} has no messages."

    parts: list[str] = []
    for i, msg in enumerate(messages, 1):
        headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        body = extract_body(msg)
        text = body.get("text")
        html = body.get("html")
        if text:
            content = text
        elif html:
            content = html_to_markdown(html)
        else:
            content = "(no body)"

        from_addr = headers.get("from", "")
        if is_zillow_content(from_addr, content):
            content = clean_zillow_email(content)

        content = strip_quoted_replies(content)

        if len(content) > 3000:
            content = content[:3000] + "\n...(truncated — message exceeded 3000 chars)"

        msg_id = msg.get("id", "?")
        parts.append(
            f"--- Message {i}/{len(messages)} (ID: {msg_id}) ---\n"
            f"From: {from_addr or '?'}\n"
            f"To: {headers.get('to', '?')}\n"
            f"Date: {headers.get('date', '?')}\n"
            f"Subject: {headers.get('subject', '(no subject)')}\n\n"
            f"{content}"
        )

    result = "\n\n".join(parts)
    if len(result) > 15000:
        result = result[:15000] + "\n\n...(truncated — thread exceeded 15000 chars)"
    return result


async def send_email_core(
    to: list[str],
    subject: str,
    body: str,
    *,
    user_email: str,
    sender_override: str | None = None,
) -> EmailSendResult:
    """Send an email via Gmail (domain-wide delegation).

    Caller is responsible for any approval gating.
    """
    creds = get_delegated_credentials(
        user_email=sender_override or user_email,
        scopes=GMAIL_SCOPES,
    )
    service = get_gmail_service(creds)
    try:
        sent = await send_email_via_service(
            service,
            to=", ".join(to),
            subject=subject,
            message_text=body,
            sender=sender_override or user_email,
        )
    except Exception as exc:
        raise ExternalServiceError(f"Gmail send failed: {exc}") from exc

    return EmailSendResult(
        to=list(to),
        subject=subject,
        from_address=sender_override or user_email,
        message_id=sent.get("id") if isinstance(sent, dict) else None,
    )


async def save_email_draft_core(
    to: list[str],
    subject: str,
    body: str,
    *,
    user_email: str,
    body_html: str | None = None,
    cc: list[str] | None = None,
    reply_to_message_id: str | None = None,
    draft_id: str | None = None,
) -> EmailDraftResult:
    """Save an email as a draft in ``user_email``'s Gmail. Nothing is sent.

    A reply draft goes into the thread of ``reply_to_message_id``, which must
    be a message in the same mailbox. With ``draft_id`` that draft's whole
    content is replaced. Needs no approval: a draft reaches nobody until a
    person sends it from Gmail.

    Raises:
        NotFoundError: the message to reply to, or the draft to replace, is
            not in this mailbox. Nothing was saved.
        ExternalServiceError: Gmail refused the request.
    """
    creds = get_delegated_credentials(user_email=user_email, scopes=GMAIL_SCOPES)
    service = get_gmail_service(creds)

    threading: dict[str, str] = {}
    try:
        if reply_to_message_id:
            found = await asyncio.to_thread(get_threading_headers, service, reply_to_message_id)
            if not found:
                raise NotFoundError(
                    f"No draft was saved: message {reply_to_message_id} was not found in "
                    f"{user_email}. Check the message ID."
                )
            threading = found
        draft = await asyncio.to_thread(
            save_draft_via_service,
            service,
            to=", ".join(addr.strip() for addr in to),
            cc=", ".join(addr.strip() for addr in cc or []) or None,
            subject=subject,
            message_text=body,
            message_html=body_html or None,
            sender=user_email,
            draft_id=draft_id or None,
            **threading,
        )
    except HttpError as exc:
        if draft_id and exc.resp.status == 404:
            raise NotFoundError(
                f"No draft was saved: draft {draft_id} was not found in {user_email}. It may "
                "have been sent or deleted. Call again without draft_id to save a new draft."
            ) from exc
        raise ExternalServiceError(f"Gmail draft save failed: {exc}") from exc

    thread_id = (draft.get("message") or {}).get("threadId")
    in_thread = bool(threading)
    place = f"all/{thread_id}" if in_thread and thread_id else "drafts"
    return EmailDraftResult(
        mailbox=user_email,
        draft_id=draft.get("id"),
        thread_id=thread_id,
        replaced=bool(draft_id),
        in_thread=in_thread,
        # authuser picks this mailbox out of the accounts the browser is signed in to.
        link=f"https://mail.google.com/mail/?authuser={quote(user_email)}#{place}",
    )
