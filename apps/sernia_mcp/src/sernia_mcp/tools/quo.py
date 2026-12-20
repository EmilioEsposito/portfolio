"""MCP wrappers for Quo (OpenPhone) read tools.

Send tools live in ``approvals.py`` — they use the FastMCPApp pattern for
deterministic server-side enforcement (tool-visibility split).
"""

from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastmcp.exceptions import ToolError

from sernia_mcp.clients.quo import build_quo_client
from sernia_mcp.core.errors import CoreError
from sernia_mcp.core.quo import tasks
from sernia_mcp.core.quo.contact_writes import (
    CustomField,
    Email,
    PhoneNumber,
    create_contact_core,
)
from sernia_mcp.core.quo.contacts import (
    get_call_details_core,
    get_thread_messages_core,
    list_active_threads_core,
    search_contacts_core,
)
from sernia_mcp.core.quo.reads import QuoTaskReads
from sernia_mcp.server import mcp


@mcp.tool
async def quo_search_contacts(query: str) -> str:
    """Fuzzy-search Quo (OpenPhone) contacts by name, phone number, or company.

    Returns the top matching contacts as JSON. Tolerates typos.
    """
    try:
        return await search_contacts_core(query)
    except CoreError as e:
        raise ToolError(f"quo_search_contacts failed: {e}") from e


@mcp.tool
async def quo_get_call_details(call_id: str, transcript_max_chars: int = 4000) -> str:
    """Fetch a Quo call's summary AND transcript in one shot, rendered as
    markdown (summary on top with next steps, transcript below). Use this with
    the Call ID surfaced by ``quo_list_active_sms_threads`` or
    ``quo_get_thread_messages``.

    Args:
        call_id: The Quo call ID (``AC...``).
        transcript_max_chars: Max characters of transcript dialogue to include
            (default 4000). Pass a larger value when you need the full
            transcript of a long call.
    """
    try:
        return await get_call_details_core(
            call_id,
            transcript_max_chars=transcript_max_chars,
        )
    except CoreError as e:
        raise ToolError(f"quo_get_call_details failed: {e}") from e


@mcp.tool
async def quo_get_thread_messages(
    phone_number: str | list[str],
    max_results: int = 20,
    inbox: Literal["team", "ai"] | None = None,
) -> str:
    """Get recent SMS + calls with a contact, OR a group via a list of phones.

    Returns SMS messages and calls interleaved chronologically, enriched with
    contact names. Each line's timestamp is annotated with its age (e.g.
    ``· 1 year ago``) — always check it before acting: an old message is
    history, not a new report, even when its wording says "this morning". Call
    entries include the Call ID — pass it to ``quo_get_call_details`` to read
    the call's summary + transcript.

    **1:1 line selection**: internal Sernia Capital LLC contacts (including
    Peppino and the shared team contact) are read on the AI Intern line.
    Other contacts are read on the tenant-facing shared team line.
    A shared team phone number is one participant, not a group of staff.

    **Group threads**: reads recent messages using Quo's group participants
    filter and verifies every conversationId. If history is unavailable,
    the output labels the last activity and separate 1:1 context as partial.
    Use ``quo_list_active_sms_threads`` to discover group participants.

    Args:
        phone_number: A single phone in E.164 (1:1 thread) OR a list of
            phones (group thread).
        inbox: Optional explicit line ("team" or "ai"), as labeled by the
            inbox listing. Omit for automatic internal/external routing
            (groups search both). Use to inspect older history on another line.
        max_results: Max items per type to return per participant
            (default 20 messages + 20 calls).
    """
    try:
        return await get_thread_messages_core(phone_number, max_results=max_results, inbox=inbox)
    except CoreError as e:
        raise ToolError(f"quo_get_thread_messages failed: {e}") from e


@mcp.tool
async def quo_list_active_sms_threads(
    max_results: int = 20,
    updated_after_days: int | None = None,
) -> str:
    """List active conversation threads across the shared team and AI lines.

    Includes internal task replies on the AI line and tenant/vendor threads
    on the shared line. Each result labels its inbox. Done threads are
    excluded; absence here alone does not prove missing history.

    Mirrors the Quo active inbox: returns all non-'done' threads (Quo marks
    'done' by snoozing 100+ years out), enriched with contact names, sorted
    by most recent activity. Each thread's snippet shows whichever activity
    is most recent — SMS or call. Call snippets include the Call ID so you
    can pass it to ``quo_get_call_details`` for the summary + transcript.

    Every "Last activity" timestamp is annotated with its age (e.g.
    ``· 3 days ago``). Threads with no activity for over 30 days are prefixed
    ``⚠️ STALE`` — a thread stays "active" until someone marks it done in Quo,
    so an old dormant thread can still appear here. Treat a STALE thread's
    newest message as history, NOT a new report.

    Use this for "what threads need attention right now" — for a specific
    conversation's full thread history, use ``quo_get_thread_messages``. For
    recurring / scheduled sweeps, pass ``updated_after_days`` (e.g. 7) so you
    only see recently-active threads.

    Args:
        max_results: Max threads to return (default 20).
        updated_after_days: Optional — only include threads updated within
            this many days. Omit for all active threads (matches Quo inbox);
            set it for scheduled checks to exclude dormant threads.
    """
    try:
        return await list_active_threads_core(
            max_results=max_results,
            updated_after_days=updated_after_days,
        )
    except CoreError as e:
        raise ToolError(f"quo_list_active_sms_threads failed: {e}") from e


@mcp.tool
async def quo_create_contact(
    first_name: str,
    last_name: str,
    company: str | None = None,
    role: str | None = None,
    phone_numbers: list[PhoneNumber] | None = None,
    emails: list[Email] | None = None,
    tags: list[str] | None = None,
    custom_fields: list[CustomField] | None = None,
) -> str:
    """Create a new Quo (OpenPhone) contact.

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
    try:
        return await create_contact_core(
            first_name,
            last_name,
            company=company,
            role=role,
            phone_numbers=phone_numbers,
            emails=emails,
            tags=tags,
            custom_fields=custom_fields,
        )
    except CoreError as e:
        raise ToolError(f"quo_create_contact failed: {e}") from e


@asynccontextmanager
async def task_client():
    """Use the service's rate-limited client and report provider failures over MCP."""
    try:
        async with build_quo_client() as client:
            yield client
    except httpx.HTTPStatusError as error:
        raise ToolError(f"Quo task request failed (HTTP {error.response.status_code}).") from error
    except httpx.RequestError as error:
        raise ToolError(
            "Quo did not confirm the task request. Check the task before retrying."
        ) from error


@mcp.tool
async def quo_list_tasks(max_results: tasks.PageSize = 25, page_token: str | None = None) -> dict:
    """List one page of Quo tasks, including task IDs and the next page token."""
    async with task_client() as client:
        return await QuoTaskReads(client).quo_list_tasks(max_results, page_token)


@mcp.tool
async def quo_get_task(task_id: tasks.TaskId) -> dict:
    """Read a Quo task by its TK ID, including current title and description."""
    async with task_client() as client:
        return await QuoTaskReads(client).quo_get_task(task_id)


@mcp.tool
async def quo_create_task(task: tasks.NewTask) -> dict:
    """Create a task when the user chooses Quo. Omit link IDs for an organization-wide task."""
    async with task_client() as client:
        return await tasks.create_task(client, task)


@mcp.tool
async def quo_update_task(task_id: tasks.TaskId, change: tasks.TaskChange) -> dict:
    """Update one aspect of a Quo task per call. For text edits supply both title and
    description, reading the task first to preserve whichever field the user wants to keep.
    """
    async with task_client() as client:
        return await tasks.update_task(client, task_id, change)
