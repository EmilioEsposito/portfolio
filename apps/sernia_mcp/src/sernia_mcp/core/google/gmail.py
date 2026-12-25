"""Gmail search / read / draft / send via Google domain-wide delegation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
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
from sernia_mcp.core.google._email_cleanup import (
    clean_zillow_email,
    html_to_markdown,
    is_zillow_content,
    strip_quoted_replies,
)
from sernia_mcp.core.types import EmailDraftResult, EmailSendResult


@dataclass(frozen=True)
class GmailReads:
    """The selected mailbox, credentials and rendering policy stay outside tool input.

    Only Sernia AI supplies a summarizer. The connector preserves raw single
    messages and deterministic thread truncation without an inference dependency.
    """

    mailbox: str
    service: Callable[[str], Any]
    fetch: Callable[[Any, str], Awaitable[dict | None]]
    extract: Callable[[dict], dict]
    zillow: Callable[[str, str], bool]
    summarize: Callable[[str, int], Awaitable[str]] | None = None

    # Private caller callback. The public tool schema and response remain unchanged.
    on_search: Callable[[bool], None] | None = None

    async def google_search_emails(self, query: str, max_results: int = 10) -> str:
        """Search Gmail and return message and thread IDs with snippets."""
        return await asyncio.to_thread(self._search, query, max_results)

    def _search(self, query: str, max_results: int) -> str:
        service = self.service(self.mailbox)
        results = (
            service.users().messages().list(userId="me", q=query, maxResults=max_results).execute()
        )
        messages = results.get("messages", [])
        if self.on_search:
            valid = (
                isinstance(results.get("messages"), list) or results.get("resultSizeEstimate") == 0
            )
            self.on_search(valid and not results.get("nextPageToken"))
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
            headers = {
                h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])
            }
            lines.append(
                f"[{headers.get('date', '?')}] From: {headers.get('from', '?')}\n"
                f"  Subject: {headers.get('subject', '(no subject)')}\n"
                f"  Snippet: {msg.get('snippet', '')}\n"
                f"  ID: {msg_ref['id']}  Thread: {msg_ref.get('threadId', '?')}"
            )
        return "\n\n".join(lines)

    def _body(self, message: dict, from_addr: str, *, thread: bool) -> str:
        """Decode and clean a message in a worker. Single connector reads stay raw."""
        body = self.extract(message)
        text, html = body.get("text"), body.get("html")
        content = text or html or "(no body)"
        if not thread and not self.summarize:
            return content
        if html and (not text or (self.summarize and text == html)):
            content = html_to_markdown(html)
        if self.zillow(from_addr, content):
            content = clean_zillow_email(content)
        return strip_quoted_replies(content) if thread else content

    async def google_read_email(self, message_id: str) -> str:
        """Read a message in the bound mailbox."""
        service = await asyncio.to_thread(self.service, self.mailbox)
        message = await self.fetch(service, message_id)
        if not message:
            return f"Email {message_id} not found (may have been deleted)."

        headers = {
            h["name"].lower(): h["value"] for h in message.get("payload", {}).get("headers", [])
        }
        from_addr = headers.get("from", "" if self.summarize else "?")
        content = await asyncio.to_thread(self._body, message, from_addr, thread=False)

        thread_id = message.get("threadId", "?")

        result = (
            f"From: {from_addr}\n"
            f"To: {headers.get('to', '?')}\n"
            f"Date: {headers.get('date', '?')}\n"
            f"Subject: {headers.get('subject', '(no subject)')}\n"
            f"Message ID: {message_id}\n"
            f"Thread ID: {thread_id}\n\n"
            f"{content}"
        )
        if self.summarize and len(result) > 5000:
            return await self.summarize(result, 5000)
        return result

    async def google_read_email_thread(self, thread_id: str) -> str:
        """Read one thread with quoted replies collapsed and per-client length limits."""
        service = await asyncio.to_thread(self.service, self.mailbox)
        try:
            request = service.users().threads().get(userId="me", id=thread_id, format="full")
            thread = await asyncio.to_thread(request.execute)
        except HttpError as e:
            if e.resp.status == 404:
                if self.summarize:
                    return (
                        f"Thread {thread_id} not found in {self.mailbox}. "
                        "Thread IDs are mailbox-specific — try with a different user_email_account "
                        "(e.g. emilio@serniacapital.com or all@serniacapital.com)."
                    )
                return (
                    f"Thread {thread_id} not found in {self.mailbox}. "
                    "Thread IDs are mailbox-specific — try a different user_email_account."
                )
            raise

        messages = thread.get("messages", [])
        if not messages:
            return f"Thread {thread_id} has no messages."

        parts: list[str] = []
        for i, msg in enumerate(messages, 1):
            headers = {
                h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])
            }
            from_addr = headers.get("from", "")
            content = await asyncio.to_thread(self._body, msg, from_addr, thread=True)

            if len(content) > 3000:
                content = (
                    await self.summarize(content, 3000)
                    if self.summarize
                    else content[:3000] + "\n...(truncated — message exceeded 3000 chars)"
                )

            msg_id = msg.get("id", "?")
            parts.append(
                f"--- Message {i}/{len(messages)} (ID: {msg_id}) ---\n"
                f"From: {from_addr if self.summarize else from_addr or '?'}\n"
                f"To: {headers.get('to', '?')}\n"
                f"Date: {headers.get('date', '?')}\n"
                f"Subject: {headers.get('subject', '(no subject)')}\n\n"
                f"{content}"
            )

        result = "\n\n".join(parts)
        if len(result) > 15000:
            result = (
                await self.summarize(result, 15000)
                if self.summarize
                else result[:15000] + "\n\n...(truncated — thread exceeded 15000 chars)"
            )
        return result


def _connector_mailbox(user_email: str) -> GmailReads:
    def service(account: str):
        creds = get_delegated_credentials(user_email=account, scopes=GMAIL_SCOPES)
        return get_gmail_service(creds)

    return GmailReads(
        user_email,
        service,
        lambda service, uid: asyncio.to_thread(get_message, service, uid),
        extract_body,
        is_zillow_content,
    )


async def search_emails_core(query: str, *, user_email: str, max_results: int = 10) -> str:
    return await _connector_mailbox(user_email).google_search_emails(query, max_results)


async def read_email_core(message_id: str, *, user_email: str) -> str:
    return await _connector_mailbox(user_email).google_read_email(message_id)


async def read_email_thread_core(thread_id: str, *, user_email: str) -> str:
    return await _connector_mailbox(user_email).google_read_email_thread(thread_id)


@dataclass(frozen=True)
class GmailSend:
    """One delivery authorized by the caller's approval and sender policy."""

    sender: str
    submit: Callable[..., Awaitable[dict]]

    async def google_send_email(
        self, to: list[str], subject: str, body: str, body_html: str = ""
    ) -> EmailSendResult:
        """Send the approved message once. Threading and delegation are bound by the caller."""
        sent = await self.submit(
            to=", ".join(addr.strip() for addr in to),
            subject=subject,
            message_text=body,
            message_html=body_html or None,
            sender=self.sender,
        )
        return EmailSendResult(
            to=list(to),
            subject=subject,
            from_address=self.sender,
            message_id=sent.get("id") if isinstance(sent, dict) else None,
        )


@dataclass(frozen=True)
class GmailDraft:
    """A draft can only use a message thread from the same delegated mailbox."""

    mailbox: str
    threading: dict[str, str]
    save: Callable[..., Awaitable[dict]]

    async def google_save_email_draft(
        self,
        to: list[str],
        subject: str,
        body: str,
        body_html: str | None = None,
        cc: list[str] | None = None,
        draft_id: str | None = None,
    ) -> EmailDraftResult:
        """Create or replace a draft without sending."""
        draft = await self.save(
            to=", ".join(addr.strip() for addr in to),
            cc=", ".join(addr.strip() for addr in cc or []) or None,
            subject=subject,
            message_text=body,
            message_html=body_html or None,
            sender=self.mailbox,
            draft_id=draft_id or None,
            **self.threading,
        )
        thread_id = (draft.get("message") or {}).get("threadId")
        in_thread = bool(self.threading)
        place = f"all/{thread_id}" if in_thread and thread_id else "drafts"
        return EmailDraftResult(
            mailbox=self.mailbox,
            draft_id=draft.get("id"),
            thread_id=thread_id,
            replaced=bool(draft_id),
            in_thread=in_thread,
            # authuser picks this mailbox out of the accounts the browser is signed in to.
            link=f"https://mail.google.com/mail/?authuser={quote(self.mailbox)}#{place}",
        )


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

    async def submit(*, message_html: str | None, **fields: Any) -> dict:
        # The connector card reviews plain text only.
        if message_html:
            raise ValueError("The connector did not approve HTML.")
        return await send_email_via_service(service, **fields)

    try:
        return await GmailSend(sender_override or user_email, submit).google_send_email(
            to, subject, body
        )
    except Exception as exc:
        raise ExternalServiceError(f"Gmail send failed: {exc}") from exc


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

        async def save(**fields: Any) -> dict:
            return await asyncio.to_thread(save_draft_via_service, service, **fields)

        return await GmailDraft(user_email, threading, save).google_save_email_draft(
            to, subject, body, body_html, cc, draft_id
        )
    except HttpError as exc:
        if draft_id and exc.resp.status == 404:
            raise NotFoundError(
                f"No draft was saved: draft {draft_id} was not found in {user_email}. It may "
                "have been sent or deleted. Call again without draft_id to save a new draft."
            ) from exc
        raise ExternalServiceError(f"Gmail draft save failed: {exc}") from exc
