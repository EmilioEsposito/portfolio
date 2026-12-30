"""Quo contact search + conversation thread retrieval (SMS + calls)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx

from sernia_mcp.clients._fuzzy import fuzzy_filter_json
from sernia_mcp.clients.quo import build_quo_client, get_all_contacts
from sernia_mcp.clients.rate_limit import expect_not_found
from sernia_mcp.config import (
    QUO_INTERNAL_COMPANY,
    QUO_SERNIA_AI_PHONE_ID,
    QUO_SHARED_EXTERNAL_PHONE_ID,
)
from sernia_mcp.core.errors import ExternalServiceError
from sernia_mcp.core.quo.reads import QuoContactReads
from sernia_mcp.core.quo.recipients import is_internal_sms_contact

# OpenPhone's list endpoints (``/v1/messages``, ``/v1/calls``) cap ``maxResults``
# at 100 per page; anything higher is rejected with an HTTP 400. Tool callers
# (the agent) pick ``max_results`` freely, so clamp before building the request
# to avoid an error-level 400 span (which trips the "Error-level records" alert)
# followed by a self-correcting retry.
OPENPHONE_MAX_RESULTS_PER_PAGE = 100


def _build_phone_map(contacts: list[dict]) -> dict[str, str]:
    phone_map: dict[str, str] = {}
    for c in contacts:
        defaults = c.get("defaultFields", {})
        first = defaults.get("firstName") or ""
        last = defaults.get("lastName") or ""
        name = f"{first} {last}".strip() or defaults.get("company") or "Unknown"
        for pn in defaults.get("phoneNumbers", []) or []:
            val = pn.get("value") if isinstance(pn, dict) else pn
            if val:
                phone_map[val] = name
    return phone_map


def _is_done_conversation(conv: dict) -> bool:
    """Quo marks a conversation 'done' by snoozing it 100+ years out."""
    snoozed = conv.get("snoozedUntil")
    if not snoozed:
        return False
    try:
        return snoozed[:4] > "2100"
    except TypeError, IndexError:
        return False


# Threads whose most recent activity is older than this are flagged as stale in
# ``list_active_threads_core``. Quo only drops a thread from the "active" set
# when someone marks it "done" (snoozed 100+ years); an un-actioned thread
# stays active forever. Without an explicit age signal the model has read a
# year-old message as a fresh report — see the ``_relative_age`` docstring.
STALE_THREAD_DAYS = 30


def _parse_iso(created: str | None) -> datetime | None:
    """Parse a Quo ISO-8601 timestamp to an aware UTC datetime, or None."""
    if not created or not isinstance(created, str):
        return None
    try:
        ts = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError, TypeError:
        return None
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


def _relative_age(created: str | None, now: datetime | None = None) -> str:
    """Human-readable age of an ISO-8601 timestamp, e.g. "3 hours ago",
    "2 days ago", "1 year ago". Returns "" when ``created`` can't be parsed.

    Every activity timestamp these read tools render is annotated with this so
    the model never has to diff raw ISO dates against "today" in its head. That
    date math is exactly where it has failed before: a message dated
    ``2025-07-23`` that says "leak this morning", surfaced on ``2026-07-23`` (an
    *exact* one-year collision), got logged as a brand-new maintenance report. A
    literal "1 year ago" on the line removes that ambiguity.
    """
    ts = _parse_iso(created)
    if ts is None:
        return ""
    now = now or datetime.now(UTC)
    secs = (now - ts).total_seconds()
    if secs < -60:
        return "in the future"
    minutes, hours = secs / 60, secs / 3600
    days = hours / 24
    if secs < 90:
        return "just now"
    if minutes < 90:
        return f"{round(minutes)} minutes ago"
    if hours < 36:
        return f"{round(hours)} hours ago"
    if days < 45:
        return f"{round(days)} days ago"
    if days < 365:
        return f"{round(days / 30)} months ago"
    years = round(days / 365)
    return f"{years} year{'s' if years != 1 else ''} ago"


def _ts(created: str | None, now: datetime | None = None) -> str:
    """Render a timestamp with its relative age for a thread/activity line:
    ``2025-07-23T08:58:00Z · 1 year ago``. Falls back to the raw value (or
    ``?``) when the timestamp is missing or unparseable."""
    label = created or "?"
    age = _relative_age(created, now)
    return f"{label} · {age}" if age else label


def _format_call_snippet(call: dict) -> str:
    """One-line snippet for a call activity, including the Call ID so the
    caller can fetch summary + transcript via ``get_call_details_core``."""
    direction = call.get("direction") or "?"
    duration = call.get("duration")
    status = call.get("status") or ""
    dur_str = f"{duration}s" if isinstance(duration, int) else "?s"
    bits = [direction, dur_str]
    if status and status != "completed":
        bits.append(status)
    return f"Call ({', '.join(bits)}) — Call ID {call.get('id', '?')}"


async def _fetch_latest_message(
    client: httpx.AsyncClient,
    phone: str,
    phone_number_id: str = QUO_SHARED_EXTERNAL_PHONE_ID,
) -> dict | None:
    """Fetch the most recent SMS for a phone on the selected line."""
    try:
        resp = await client.get(
            "/v1/messages",
            params={
                "phoneNumberId": phone_number_id,
                "participants": phone,
                "maxResults": "1",
            },
        )
        resp.raise_for_status()
    except httpx.HTTPError:
        return None
    msgs = resp.json().get("data", [])
    return msgs[0] if msgs else None


async def _fetch_latest_call(
    client: httpx.AsyncClient,
    phone: str,
    phone_number_id: str = QUO_SHARED_EXTERNAL_PHONE_ID,
) -> dict | None:
    """Fetch the most recent call for a phone on the selected line."""
    try:
        resp = await client.get(
            "/v1/calls",
            params={
                "phoneNumberId": phone_number_id,
                "participants": phone,
                "maxResults": "1",
            },
        )
        resp.raise_for_status()
    except httpx.HTTPError:
        return None
    calls = resp.json().get("data", [])
    return calls[0] if calls else None


async def _fetch_message_by_id(
    client: httpx.AsyncClient,
    activity_id: str,
) -> dict | None:
    try:
        resp = await client.get(f"/v1/messages/{activity_id}")
        resp.raise_for_status()
    except httpx.HTTPError:
        return None
    return resp.json().get("data")


async def _fetch_call_by_id(
    client: httpx.AsyncClient,
    activity_id: str,
) -> dict | None:
    try:
        resp = await client.get(f"/v1/calls/{activity_id}")
        resp.raise_for_status()
    except httpx.HTTPError:
        return None
    return resp.json().get("data")


async def _fetch_activity_by_id(
    client: httpx.AsyncClient,
    activity_id: str,
) -> dict | None:
    """Fetch a Quo activity (message or call) by its ``AC...`` ID.

    Both share the same ID prefix and the conversation object exposes only
    ``lastActivityId`` (no type marker), so we probe both endpoints in
    parallel and return whichever succeeds. Also useful as a fallback when
    group history is temporarily unavailable.
    """
    msg, call = await asyncio.gather(
        _fetch_message_by_id(client, activity_id),
        _fetch_call_by_id(client, activity_id),
    )
    if call is not None:
        return call | {"_kind": "call"}
    if msg is not None:
        return msg | {"_kind": "message"}
    return None


async def _fetch_group_messages(
    client: httpx.AsyncClient,
    conversation: dict,
    participants: list[str],
    max_results: int,
) -> list[dict] | None:
    """Read a group using Quo's repeated, unbracketed participants filter.

    Since June 18, 2026 Quo supports group history and returns conversationId.
    Reject mismatched results instead of mistaking a 1:1 thread for the group.
    None means unavailable/untrusted; [] means a successful empty response.
    """
    if not conversation.get("id") or not conversation.get("phoneNumberId"):
        return None
    params = [
        ("phoneNumberId", conversation["phoneNumberId"]),
        ("maxResults", str(max(1, min(max_results, OPENPHONE_MAX_RESULTS_PER_PAGE)))),
        *(("participants", p) for p in sorted(set(participants))),
    ]
    try:
        response = await client.get("/v1/messages", params=params)
        response.raise_for_status()
    except httpx.HTTPError:
        return None
    messages = response.json().get("data", [])
    if any(m.get("conversationId") != conversation["id"] for m in messages):
        return None
    return sorted(
        (m | {"_kind": "message"} for m in messages),
        key=lambda m: m.get("createdAt", ""),
    )


async def _find_group_conversation(
    client: httpx.AsyncClient,
    participants: list[str],
    phone_number_id: str | None = None,
    *,
    lines: tuple[str, str] = (QUO_SHARED_EXTERNAL_PHONE_ID, QUO_SERNIA_AI_PHONE_ID),
) -> dict | None:
    """Find the OpenPhone conversation whose participants exactly match
    the given set (regardless of ordering). Returns None if none found.
    Pages through up to 5 pages of conversations (~500) per line — enough
    for an active inbox of any realistic size.

    Searches the shared team number first, then the AI line: all-internal
    group texts are created on the AI line (see ``resolve_group_sms_routing``),
    so a shared-line-only lookup would never find them.
    """
    target = frozenset(participants)
    phone_ids = (phone_number_id,) if phone_number_id else lines
    for phone_id in phone_ids:
        page_token: str | None = None
        for _ in range(5):
            params: list[tuple[str, str]] = [
                ("phoneNumbers", phone_id),
                ("maxResults", "100"),
            ]
            if page_token:
                params.append(("pageToken", page_token))
            try:
                resp = await client.get("/v1/conversations", params=params)
                resp.raise_for_status()
            except httpx.HTTPError:
                break  # try the next line rather than giving up entirely
            data = resp.json()
            for conv in data.get("data", []):
                if conv.get("phoneNumberId") and conv["phoneNumberId"] != phone_id:
                    continue
                if frozenset(conv.get("participants") or []) == target:
                    return conv
            page_token = data.get("nextPageToken")
            if not page_token:
                break
    return None


def _contact_reads(client: httpx.AsyncClient) -> QuoContactReads:
    return QuoContactReads(
        client=client,
        contacts=get_all_contacts,
        fuzzy=fuzzy_filter_json,
        phone_map=_build_phone_map,
        timestamp=_ts,
        trace_context=expect_not_found,
    )


async def get_call_details_core(call_id: str, transcript_max_chars: int = 4000) -> str:
    async with build_quo_client() as client:
        return await _contact_reads(client).quo_get_call_details(call_id, transcript_max_chars)


async def search_contacts_core(query: str) -> str:
    async with build_quo_client() as client:
        return await _contact_reads(client).quo_search_contacts(query)


async def _fetch_one_to_one_thread(
    client: httpx.AsyncClient,
    phone_number: str,
    max_results: int,
    phone_number_id: str = QUO_SHARED_EXTERNAL_PHONE_ID,
    *,
    on_messages: Callable[[list[dict], bool], None] | None = None,
) -> tuple[list[dict], list[dict]] | str:
    """Fetch SMS + call list for a single phone (1:1 thread).

    Returns ``(messages, calls)`` on success, or an error string on failure.
    """

    page_size = max(1, min(max_results, OPENPHONE_MAX_RESULTS_PER_PAGE))

    async def _fetch(path: str) -> dict:
        resp = await client.get(
            path,
            params={
                "phoneNumberId": phone_number_id,
                "participants": phone_number,
                "maxResults": str(page_size),
            },
        )
        resp.raise_for_status()
        return resp.json()

    try:
        # Let both reads finish before reporting a failure. Otherwise the caller
        # closes the client under the slower one, and the transport takes the
        # broken connection for a network error and sends that request again.
        results = await asyncio.gather(
            _fetch("/v1/messages"),
            _fetch("/v1/calls"),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        msg_data, call_data = results
    except httpx.HTTPError as exc:
        return f"Error fetching thread for {phone_number}: {exc}"

    if on_messages:
        on_messages(msg_data.get("data", []), bool(msg_data.get("nextPageToken")))
    return msg_data.get("data", []), call_data.get("data", [])


def _message_ids(item: dict) -> str:
    """Identify the source SMS and thread for Quo task links."""
    labels = []
    if isinstance(activity_id := item.get("id"), str) and activity_id.startswith("AC"):
        labels.append(f"Message ID {activity_id}")
    if conversation_id := item.get("conversationId"):
        labels.append(f"Conversation ID {conversation_id}")
    return f" [{' · '.join(labels)}]" if labels else ""


def _render_thread(
    messages: list[dict],
    calls: list[dict],
    contact_name: str,
    phone_number: str,
    phone_map: dict[str, str],
    *,
    header_prefix: str = "Thread with",
    now: datetime | None = None,
) -> str:
    """Render a chronological thread (SMS + calls interleaved)."""
    now = now or datetime.now(UTC)
    items: list[tuple[str, dict]] = [("message", m) for m in messages] + [
        ("call", c) for c in calls
    ]
    items.sort(key=lambda kv: kv[1].get("createdAt", ""))

    lines: list[str] = [
        f"{header_prefix} {contact_name} ({phone_number}) — "
        f"{len(messages)} message{'s' if len(messages) != 1 else ''}, "
        f"{len(calls)} call{'s' if len(calls) != 1 else ''}\n"
    ]

    for kind, item in items:
        created = _ts(item.get("createdAt"), now)
        if kind == "call":
            direction = item.get("direction", "?")
            duration = item.get("duration")
            dur_str = f"{duration}s" if isinstance(duration, int) else "?s"
            status = item.get("status") or ""
            status_str = f", {status}" if status and status != "completed" else ""
            arrow = (
                f"{contact_name} → Sernia Capital"
                if direction == "incoming"
                else f"Sernia Capital → {contact_name}"
            )
            lines.append(
                f"[{created}] CALL {arrow} ({direction}, {dur_str}{status_str}) "
                f"— Call ID {item.get('id', '?')}"
            )
        else:
            direction = item.get("direction", "?")
            text = item.get("text") or item.get("body") or "(no text)"
            sender_phone = item.get("from_") or item.get("from", "?")

            if direction == "outgoing":
                sender_name = "Sernia Capital"
                recipient_name = contact_name
            else:
                sender_name = (
                    phone_map.get(sender_phone, sender_phone)
                    if isinstance(sender_phone, str)
                    else "?"
                )
                recipient_name = "Sernia Capital"

            if len(text) > 500:
                text = text[:500] + "..."

            lines.append(
                f"[{created}]{_message_ids(item)} {sender_name} → {recipient_name}: {text}"
            )

    return "\n".join(lines)


def _format_group_activity_line(
    item: dict,
    phone_map: dict[str, str],
    now: datetime | None = None,
) -> str:
    """Render a single group-thread activity (message or call) as one line."""
    created = _ts(item.get("createdAt"), now)
    if item.get("_kind") == "call":
        direction = item.get("direction", "?")
        duration = item.get("duration")
        dur_str = f"{duration}s" if isinstance(duration, int) else "?s"
        return f"[{created}] CALL ({direction}, {dur_str}) — Call ID {item.get('id', '?')}"
    text = (item.get("text") or item.get("body") or "(no text)")[:500]
    sender_phone = item.get("from_") or item.get("from") or ""
    sender_name = (
        phone_map.get(sender_phone, sender_phone) if isinstance(sender_phone, str) else "?"
    )
    to_phones = item.get("to") or []
    to_names = ", ".join(phone_map.get(p, p) if phone_map.get(p, p) != p else p for p in to_phones)
    return f"[{created}]{_message_ids(item)} {sender_name} → {to_names}: {text}"


def _render_group_thread_from_db(
    activities: list[dict],
    participants: list[str],
    phone_map: dict[str, str],
    now: datetime | None = None,
) -> str:
    """Format a sequence of group-thread activities (from the events table)
    as a single chronological thread, similar to ``_render_thread`` but
    aware that messages can have multiple recipients."""
    now = now or datetime.now(UTC)
    lines: list[str] = []
    msg_count = sum(1 for a in activities if a.get("_kind") == "message")
    call_count = sum(1 for a in activities if a.get("_kind") == "call")
    label = ", ".join(
        f"{phone_map.get(p, p)} ({p})" if phone_map.get(p, p) != p else p for p in participants
    )
    lines.append(
        f"Group thread with {label} — "
        f"{msg_count} message{'s' if msg_count != 1 else ''}, "
        f"{call_count} call{'s' if call_count != 1 else ''}\n"
    )

    for item in activities:
        created = _ts(item.get("createdAt"), now)
        if item.get("_kind") == "call":
            direction = item.get("direction") or "?"
            dur = item.get("duration")
            dur_str = f"{dur}s" if isinstance(dur, int) else "?s"
            lines.append(
                f"[{created}] CALL ({direction}, {dur_str}) — Call ID {item.get('id', '?')}"
            )
        else:
            sender_phone = item.get("from") or ""
            sender_name = phone_map.get(sender_phone, sender_phone) if sender_phone else "?"
            to_phones = item.get("to") or []
            to_names = ", ".join(
                phone_map.get(p, p) if phone_map.get(p, p) != p else p for p in to_phones
            )
            text = (item.get("text") or "(no text)")[:500]
            lines.append(f"[{created}]{_message_ids(item)} {sender_name} → {to_names}: {text}")

    return "\n".join(lines)


_E164_RE = re.compile(r"\+[1-9]\d{7,14}")


@dataclass(frozen=True)
class QuoThreads:
    """Both clients share Quo pagination, line selection and history rendering.

    The agent also has a local webhook history fallback. Only that caller
    can read the local database. The HTTP client never receives those rows.
    """

    client: httpx.AsyncClient
    contacts: Callable[[httpx.AsyncClient], Awaitable[list[dict]]]
    phone_map: Callable[[list[dict]], dict[str, str]]
    find_group: Callable[..., Awaitable[dict | None]]
    team_line: str
    ai_line: str
    internal_company: str
    events: Callable[[str, int], Awaitable[list[dict]]] | None = None
    trace_context: Callable[[], AbstractContextManager] = nullcontext
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    # Only the application can supply page observers. Never infer completeness
    # or delivery times by parsing user-controlled snippets.
    on_listing: Callable[[bool], None] | None = None
    on_messages: Callable[[list[dict], bool], None] | None = None

    @property
    def partial_history_notice(self) -> str:
        if self.events is not None:
            return (
                "**Caveat:** This conversation has no entries in the local webhook "
                "events table, so we're falling back to OpenPhone's public API. "
                "Group history was empty, unavailable, or returned another conversation. "
                "This is partial context, not evidence that the group has no messages. What follows "
                "is (1) the most recent group activity (via the conversation's "
                "lastActivityId), and (2) each participant's 1:1 thread for context. "
                "For full group-thread history, view it in the OpenPhone app."
            )
        return (
            "**Caveat — partial data:** Group history was empty, unavailable, or "
            "returned another conversation. This is partial context, not evidence "
            "that the group has no messages. Below is the last group activity "
            "and separately labeled 1:1 context. Check Quo if more history is needed."
        )

    async def _activity(self, activity_id: str) -> dict | None:
        # One of the message/call probes normally gets a 404.
        with self.trace_context():
            return await _fetch_activity_by_id(self.client, activity_id)

    def _thread_phone_id(self, contacts: list[dict], phone: str) -> str:
        """Use the same company-based line selection as SMS sending."""
        for contact in contacts:
            fields = contact.get("defaultFields", {})
            if not is_internal_sms_contact(contact, self.internal_company):
                continue
            if any(
                (p.get("value") if isinstance(p, dict) else p) == phone
                for p in fields.get("phoneNumbers", []) or []
            ):
                return self.ai_line
        return self.team_line

    def _line_name(self, phone_id: str) -> str:
        return "Sernia AI Intern" if phone_id == self.ai_line else "Sernia Capital Team"

    async def quo_list_active_sms_threads(
        self,
        max_results: int = 20,
        updated_after_days: int | None = None,
    ) -> str:
        """Core implementation of active threads listing (no RunContext dependency).

        Scans both the shared team and AI lines: returns non-done conversations, sorted by
        most recent activity.  An optional ``updated_after_days`` narrows the window.

        For each thread, the snippet line shows whichever activity is more recent —
        SMS or call. Call snippets include the call ID so the agent can pass it to
        ``get_call_details`` for the summary + transcript.
        """
        client = self.client
        # Paginate through results to collect enough active threads.
        # ~95% of conversations are "done" (snoozed 100yr), so we must page past them.
        active: list[dict] = []
        page_token: str | None = None
        max_pages = 5  # safety limit

        for _ in range(max_pages):
            params: list[tuple[str, str]] = [
                ("phoneNumbers", self.team_line),
                ("phoneNumbers", self.ai_line),
                ("maxResults", "100"),
                ("excludeInactive", "true"),
            ]
            if updated_after_days is not None:
                cutoff = (self.clock() - timedelta(days=updated_after_days)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                )
                params.append(("updatedAfter", cutoff))
            if page_token:
                params.append(("pageToken", page_token))

            try:
                resp = await client.get("/v1/conversations", params=params)
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                if self.events is not None:
                    return f"Error fetching conversations: {exc}"
                raise ExternalServiceError(f"Quo API error: {exc}") from exc

            data = resp.json()
            if self.on_listing and not isinstance(data.get("data"), list):
                self.on_listing(False)
                return "Invalid conversation list returned by Quo."
            for conv in data.get("data", []):
                if not _is_done_conversation(conv):
                    active.append(conv)

            page_token = data.get("nextPageToken")
            if not page_token:
                break

        # Sort by most recent activity
        active.sort(key=lambda c: c.get("lastActivityAt", ""), reverse=True)
        conversations = active[:max_results]

        if self.on_listing:
            self.on_listing(not page_token and len(conversations) == len(active))
        if not conversations:
            return "No active conversation threads found."

        contacts = await self.contacts(client)
        phone_map = self.phone_map(contacts)

        # Resolve group snippets by lastActivityId so they cannot accidentally
        # display a participant's private 1:1 conversation.

        async def _fetch_snippet_1to1(phone: str, phone_id: str) -> dict | None:
            msg, call = await asyncio.gather(
                _fetch_latest_message(client, phone, phone_id),
                _fetch_latest_call(client, phone, phone_id),
                return_exceptions=False,
            )
            if msg and call:
                return (
                    msg | {"_kind": "message"}
                    if msg.get("createdAt", "") >= call.get("createdAt", "")
                    else call | {"_kind": "call"}
                )
            if call:
                return call | {"_kind": "call"}
            if msg:
                return msg | {"_kind": "message"}
            return None

        async def _fetch_snippet_for_conv(conv: dict) -> dict | None:
            participants = conv.get("participants") or []
            if len(participants) > 1:
                last_id = conv.get("lastActivityId")
                if last_id:
                    return await self._activity(last_id)
                return None
            if participants:
                return await _fetch_snippet_1to1(
                    participants[0], conv.get("phoneNumberId") or self.team_line
                )
            return None

        snippet_results = await asyncio.gather(
            *(_fetch_snippet_for_conv(c) for c in conversations),
            return_exceptions=True,
        )
        # Index by conversation id so we don't lose group-thread snippets to
        # phone-key collisions when two conversations share a participant.
        snippet_map: dict[str, dict] = {}
        for conv, result in zip(conversations, snippet_results, strict=False):
            if isinstance(result, dict):
                snippet_map[conv.get("id", "")] = result

        now = self.clock()
        lines: list[str] = []
        stale_count = 0
        for conv in conversations:
            participants = conv.get("participants", [])
            last_activity = conv.get("lastActivityAt", "?")
            conv_id = conv.get("id", "?")

            # A thread only leaves the Quo "active" set when someone marks it
            # "done"; nothing ages out on its own. Flag threads whose newest
            # activity is older than STALE_THREAD_DAYS so the agent doesn't treat
            # a long-dormant thread as something that needs attention right now.
            last_ts = _parse_iso(last_activity if last_activity != "?" else None)
            is_stale = last_ts is not None and (now - last_ts) > timedelta(days=STALE_THREAD_DAYS)
            if is_stale:
                stale_count += 1
            stale_prefix = "⚠️ STALE — " if is_stale else ""

            enriched = []
            for phone in participants:
                name = phone_map.get(phone, phone)
                enriched.append(f"{name} ({phone})" if name != phone else phone)

            snippet_line = ""
            latest = snippet_map.get(conv_id)
            if latest:
                if latest.get("_kind") == "call":
                    snippet_line = f"\n  Snippet: {_format_call_snippet(latest)}"
                else:
                    direction = latest.get("direction", "")
                    text = latest.get("text") or latest.get("body") or ""
                    if text:
                        preview = text[:80] + "..." if len(text) > 80 else text
                        if direction == "outgoing":
                            snippet_line = f"\n  Snippet: You: {preview}"
                        else:
                            sender_phone = latest.get("from_") or latest.get("from") or ""
                            sender_label = (
                                phone_map.get(sender_phone, sender_phone).split(" (")[0]
                                if sender_phone
                                else "Them"
                            )
                            snippet_line = f"\n  Snippet: {sender_label}: {preview}"

            lines.append(
                f"{stale_prefix}Thread: {', '.join(enriched)}{snippet_line}\n"
                f"  Last activity: {_ts(last_activity if last_activity != '?' else None, now)}\n"
                f"  Conversation ID: {conv_id}\n"
                f"  Inbox: {self._line_name(conv.get('phoneNumberId') or self.team_line)}"
            )

        header = f"Active threads ({len(conversations)}):"
        if page_token:
            header += "\nPartial inbox scan (500 conversations); narrow updated_after_days before concluding nothing needs attention."
        if stale_count:
            header += (
                f"\n\n⚠️ {stale_count} of these thread{'s' if stale_count != 1 else ''} "
                f"had no activity in over {STALE_THREAD_DAYS} days (marked STALE below). "
                "Their newest message is old — do NOT treat it as a new report. Check the "
                "'Last activity' age before acting, and open the thread only to follow up "
                "on something genuinely unresolved."
            )
        return f"{header}\n\n" + "\n\n".join(lines)

    async def quo_get_thread_messages(
        self,
        phone_number: str | list[str],
        max_results: int = 20,
        inbox: Literal["team", "ai"] | None = None,
    ) -> str:
        """Core implementation of thread retrieval (no RunContext dependency).

        Returns SMS messages **and calls** interleaved in chronological order.

        Accepts either a single phone (1:1 thread) or a list of phones (group
        thread). Group history comes from the Quo messages API, verified against
        the conversation ID. Webhook history is the fallback during API failures
        or indexing delays; last activity and labeled 1:1 context are the final fallback.

        Call entries include the call ID — pass it to ``get_call_details`` for
        the summary + transcript.
        """

        client = self.client
        participants_in: list[str] = (
            [phone_number] if isinstance(phone_number, str) else list(phone_number)
        )
        if len(participants_in) == 0:
            return "No phone numbers provided."

        # Reject malformed numbers before calling Quo, which answers them with a
        # 400 that surfaces as an error-level span. Agents occasionally pass
        # truncated or placeholder values (e.g. "+141234?").
        invalid = sorted({p for p in participants_in if not _E164_RE.fullmatch(p)})
        if self.events is not None and invalid:
            return (
                f"Invalid phone number(s): {', '.join(invalid)}. "
                'Use full E.164 format, e.g. "+14125551234". '
                "Look the number up with quo_search_contacts or quo_list_active_sms_threads "
                "instead of guessing."
            )

        try:
            contacts = await self.contacts(client)
        except httpx.HTTPError as exc:
            if self.events is not None:
                raise
            raise ExternalServiceError(f"Quo API error: {exc}") from exc
        phone_map = self.phone_map(contacts)

        # Deduplicate + sort so that [A, B] and [B, A] produce byte-identical
        # output. The OpenPhone conversation lookup is already order-insensitive
        # (frozenset match), but the rendered labels and per-participant sections
        # would otherwise vary by input order.
        participants_in = sorted(set(participants_in))

        if len(participants_in) == 1:
            only_phone = participants_in[0]
            phone_id = {"team": self.team_line, "ai": self.ai_line}.get(
                inbox
            ) or self._thread_phone_id(contacts, only_phone)
            result = await _fetch_one_to_one_thread(
                client, only_phone, max_results, phone_id, on_messages=self.on_messages
            )
            if isinstance(result, str):
                if self.events is not None:
                    return result
                raise ExternalServiceError(result)
            messages, calls = result
            if not messages and not calls:
                return f"No messages or calls found with {only_phone}."
            return f"Inbox: {self._line_name(phone_id)}\n" + _render_thread(
                messages,
                calls,
                phone_map.get(only_phone, only_phone),
                only_phone,
                phone_map,
            )

        # ---- Group thread path ----
        conv = await self.find_group(
            client,
            participants_in,
            {"team": self.team_line, "ai": self.ai_line}.get(inbox),
        )
        conv_id = "?"
        db_activities: list[dict] = []
        if conv is not None:
            conv_id = conv.get("id", "?")
            api_activities = await _fetch_group_messages(client, conv, participants_in, max_results)
            if api_activities:
                return _render_group_thread_from_db(api_activities, participants_in, phone_map)
            # Webhook history covers API outages and indexing delays.
            if self.events is not None:
                db_activities = await self.events(conv_id, max_results)

        if db_activities:
            # Happy path: full group thread history from DB.
            return _render_group_thread_from_db(
                db_activities,
                participants_in,
                phone_map,
            )

        # Fallback path: DB empty for this conv (older than webhook ingestion,
        # or unconfigured env). Surface what we can — last activity via API +
        # per-participant 1:1 history.
        last_activity: dict | None = None
        if conv is not None:
            last_id = conv.get("lastActivityId")
            if last_id:
                last_activity = await self._activity(last_id)

        per_participant = await asyncio.gather(
            *(
                _fetch_one_to_one_thread(client, p, max_results, self._thread_phone_id(contacts, p))
                for p in participants_in
            ),
        )

        participant_labels = ", ".join(
            f"{phone_map.get(p, p)} ({p})" if phone_map.get(p, p) != p else p
            for p in participants_in
        )
        out: list[str] = [
            f"Group thread: {participant_labels}",
            f"Conversation ID: {conv_id}",
            "",
            self.partial_history_notice,
            "",
            "## Most recent group activity",
        ]
        if last_activity is not None:
            out.append(_format_group_activity_line(last_activity, phone_map))
        else:
            out.append("_(no recent group activity available)_")

        out.append("")
        for phone, result in zip(participants_in, per_participant, strict=False):
            contact_name = phone_map.get(phone, phone)
            out.append(f"## 1:1 thread with {contact_name}")
            if isinstance(result, str):
                out.append(result)
            else:
                messages, calls = result
                if not messages and not calls:
                    out.append(f"_(no 1:1 messages or calls with {phone})_")
                else:
                    out.append(
                        _render_thread(
                            messages,
                            calls,
                            contact_name,
                            phone,
                            phone_map,
                            header_prefix="1:1 with",
                        )
                    )
            out.append("")

        return "\n".join(out).rstrip()


def _threads(client: httpx.AsyncClient) -> QuoThreads:
    return QuoThreads(
        client,
        get_all_contacts,
        _build_phone_map,
        _find_group_conversation,
        QUO_SHARED_EXTERNAL_PHONE_ID,
        QUO_SERNIA_AI_PHONE_ID,
        QUO_INTERNAL_COMPANY,
        trace_context=expect_not_found,
    )


async def list_active_threads_core(
    max_results: int = 20,
    updated_after_days: int | None = None,
) -> str:
    async with build_quo_client() as client:
        return await _threads(client).quo_list_active_sms_threads(max_results, updated_after_days)


async def get_thread_messages_core(
    phone_number: str | list[str],
    max_results: int = 20,
    inbox: Literal["team", "ai"] | None = None,
) -> str:
    async with build_quo_client() as client:
        return await _threads(client).quo_get_thread_messages(phone_number, max_results, inbox)
