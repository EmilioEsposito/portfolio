"""
Quo (formerly OpenPhone) tools — full API via FastMCP OpenAPI bridge + guarded send.

NOTE: This module was renamed from ``openphone_tools.py`` to ``quo_tools.py``
to reflect Quo's rebrand.  The underlying ``api/src/open_phone/`` service
module still uses the old name — that migration is tracked separately.

Fetches the public Quo OpenAPI spec, patches known schema issues, trims
verbose descriptions to save tokens, and exposes a curated set of MCP tools
(messages, contacts, calls, recordings, transcripts, conversations).

The native ``sendMessage_v1`` and ``listContacts_v1`` are filtered out and
replaced by custom tools:

- ``send_sms``: unified SMS with conditional approval — internal contacts
  send from the AI line (no approval), external contacts from the shared
  team number (requires HITL). Accepts a single phone or a list of 2-10
  phones for a group text (one shared thread — supported by the Quo API's
  ``to`` array on ``POST /v1/messages``, verified live 2026-08-13).
- ``search_contacts``: fuzzy search against a TTL-cached contact list (avoids
  dumping 50-item pages into the context window).

Core routing and sending logic (``SmsRouting``, ``resolve_sms_routing``,
``GroupSmsRouting``, ``resolve_group_sms_routing``, ``execute_sms``) is
exposed at module level for reuse by scheduling tools.
"""

import os
import re
from datetime import UTC, datetime
from typing import Literal

import httpx
import logfire
from fastmcp import FastMCP
from fastmcp.server.providers.openapi import MCPType, RouteMap
from pydantic import Field
from pydantic_ai import ApprovalRequired, FunctionToolset, RunContext
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.toolsets import CombinedToolset
from sernia_mcp.core.errors import ExternalServiceError, NotFoundError, ValidationError
from sernia_mcp.core.quo import contacts as threads
from sernia_mcp.core.quo import tasks
from sernia_mcp.core.quo.contact_writes import (
    ContactWrites,
    CustomField,
    Email,
    NewContact,
    PhoneNumber,
    _build_contact_payload,
)
from sernia_mcp.core.quo.contacts import _fetch_group_messages as _fetch_group_messages
from sernia_mcp.core.quo.reads import QuoContactReads
from sernia_mcp.core.quo.send_sms import SmsDelivery, SmsDirectory
from sernia_mcp.core.quo.send_sms import contact_display_name as _contact_display_name
from sernia_mcp.core.quo.send_sms import split_sms as split_sms
from sernia_mcp.core.types import GroupSmsRouting, SmsResult, SmsRouting

from api.src.open_phone import tenants
from api.src.open_phone.service import (
    find_contact_by_phone,
    get_all_contacts,
    invalidate_contact_cache,
)
from api.src.sernia_ai.config import (
    GROUP_SMS_MAX_RECIPIENTS,
    QUO_INTERNAL_COMPANY,
    QUO_SERNIA_AI_PHONE_ID,
    QUO_SHARED_EXTERNAL_PHONE_ID,
    SMS_MAX_LENGTH,
)
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.inbox_policy import review_sms
from api.src.sernia_ai.tools._logging import log_tool_error
from api.src.sernia_ai.tools.local_mcp import call_tool, require_if_selected
from api.src.utils import team_links
from api.src.utils.fuzzy_json import fuzzy_filter_json

OPENPHONE_SPEC_URL = (
    "https://openphone-public-api-prod.s3.us-west-2.amazonaws.com"
    "/public/openphone-public-api-v1-prod.json"
)

# MCP-generated tools that mutate data and require human approval.
# createContact_v1 / updateContactById_v1 replaced by custom tools with
# proper Pydantic types, first-class tags, and read-merge-write safety.
_MCP_WRITE_TOOLS = frozenset(
    {
        "deleteContact_v1",
    }
)

# Tools to keep from the MCP toolset (the rest are filtered out to save tokens).
# Contact create/update/search → custom tools; keep delete + field defs.
# getCallSummary_v1 / getCallTranscript_v1 are intentionally NOT kept — the
# custom ``get_call_details`` tool wraps both into a single curated response.
_KEEP_TOOLS = frozenset(
    {
        # Contacts
        "deleteContact_v1",
        "getContactCustomFields_v1",
        # Calls
        "listCalls_v1",
        "getCallById_v1",
    }
)


# ---------------------------------------------------------------------------
# OpenAPI spec helpers
# ---------------------------------------------------------------------------


def _fetch_and_patch_spec() -> dict:
    """Fetch the Quo (OpenPhone) OpenAPI spec, patch schema issues, and trim for tokens."""
    resp = httpx.get(OPENPHONE_SPEC_URL, follow_redirects=True, timeout=30)
    resp.raise_for_status()
    spec = resp.json()

    # Patch: the webhooks endpoint has `examples` as a bare string instead of a
    # list, which fails Pydantic validation.  Fix it in-place before parsing.
    for path_val in spec.get("paths", {}).values():
        for method_val in path_val.values():
            if not isinstance(method_val, dict):
                continue
            for param in method_val.get("parameters", []):
                schema = param.get("schema", {})
                if isinstance(schema.get("examples"), str):
                    schema["examples"] = [schema["examples"]]

    # Patch: OpenPhone message schema uses `from` as a field name, which is a
    # Python keyword. Rename to `from_` so Pydantic can parse structured content.
    _rename_keyword_fields(spec)

    # Strip examples and verbose fields from the spec to reduce token usage.
    # These are documentation-only and don't affect API behavior.
    _strip_examples(spec)

    # Simplify bloated schemas (customFields union, deprecated params) to save
    # ~1,000+ tokens per LLM call.
    _simplify_schemas(spec)

    return spec


_PYTHON_KEYWORDS = frozenset(
    {"from", "import", "class", "return", "global", "pass", "raise", "yield", "del", "assert"}
)


def _rename_keyword_fields(obj: dict | list, _depth: int = 0) -> None:
    """Rename schema property names that are Python keywords (e.g. 'from' → 'from_').

    FastMCP's json_schema_to_type fails on Python keywords in property names.
    This patches the OpenAPI spec in-place before it's parsed.
    """
    if _depth > 50:
        return
    if isinstance(obj, dict):
        # Patch 'properties' dicts in JSON schemas
        props = obj.get("properties")
        if isinstance(props, dict):
            for kw in _PYTHON_KEYWORDS:
                if kw in props:
                    props[f"{kw}_"] = props.pop(kw)
            # Also fix 'required' list references
            required = obj.get("required")
            if isinstance(required, list):
                obj["required"] = [f"{r}_" if r in _PYTHON_KEYWORDS else r for r in required]
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _rename_keyword_fields(val, _depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _rename_keyword_fields(item, _depth + 1)


def _simplify_schemas(spec: dict) -> None:
    """Simplify bloated OpenAPI schemas to reduce token usage.

    - customFields: Replace 5-variant anyOf union with a simple object schema.
      The full union (string|string[]|bool|datetime|number × nullable) adds ~500
      tokens per endpoint. The LLM doesn't need type-level detail — just key+value.
    - listCalls: Remove deprecated ``since`` param (replaced by createdAfter/Before).
    """
    # --- Simplify customFields everywhere in the spec ---
    _simplify_custom_fields(spec)

    # --- Remove deprecated params from listCalls ---
    calls_path = spec.get("paths", {}).get("/v1/calls", {})
    for method_val in calls_path.values():
        if not isinstance(method_val, dict):
            continue
        params = method_val.get("parameters", [])
        method_val["parameters"] = [p for p in params if not p.get("deprecated")]


def _simplify_custom_fields(obj, _depth: int = 0) -> None:
    """Replace verbose customFields array schema with a compact version."""
    if _depth > 50:
        return
    if isinstance(obj, dict):
        props = obj.get("properties", {})
        if "customFields" in props:
            # Replace the bloated 5-variant anyOf union with a simple schema.
            props["customFields"] = {
                "type": "array",
                "description": "Custom field values. Each item needs a 'key' (field key) and 'value' (string, number, boolean, ISO datetime, string[], or null to clear).",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string", "description": "The custom field key."},
                        "value": {"description": "The field value."},
                    },
                    "required": ["key", "value"],
                },
            }
        for val in obj.values():
            if isinstance(val, (dict, list)):
                _simplify_custom_fields(val, _depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _simplify_custom_fields(item, _depth + 1)


def _strip_examples(obj: dict | list | str, _depth: int = 0) -> None:
    """Recursively remove 'examples', 'example', and 'deprecated' noise from a spec."""
    if isinstance(obj, dict):
        # Remove example values (they bulk up parameter schemas).
        obj.pop("examples", None)
        obj.pop("example", None)
        # Trim long descriptions (keep first sentence only).
        desc = obj.get("description")
        if isinstance(desc, str) and len(desc) > 120:
            # Keep first sentence.
            period = desc.find(". ")
            if 20 < period < 200:
                obj["description"] = desc[: period + 1]
        for val in obj.values():
            _strip_examples(val, _depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _strip_examples(item, _depth + 1)


# ---------------------------------------------------------------------------
# Contact helpers — delegated to central open_phone.service
# ---------------------------------------------------------------------------


# The tenant field rules live in ``open_phone/tenants.py``, shared with the
# showing bookings' resident lookup; these names are kept for existing callers.
_get_contact_unit = tenants.get_contact_unit
_is_internal_contact = tenants.is_internal_contact
_parse_lease_date = tenants.parse_lease_date
_has_active_lease = tenants.has_active_lease
_filter_tenants_by_property_unit = tenants.filter_tenants_by_property_unit


# ---------------------------------------------------------------------------
# SMS core logic — shared by send tools and scheduling tools
# ---------------------------------------------------------------------------


def _sms_directory(client: httpx.AsyncClient, conversation_id: str) -> SmsDirectory:
    async def lookup(phone: str) -> dict | None:
        try:
            return await find_contact_by_phone(phone, client)
        except httpx.HTTPError as exc:
            log_tool_error("send_sms", exc, conversation_id=conversation_id)
            detail = (
                f"HTTP {exc.response.status_code}"
                if isinstance(exc, httpx.HTTPStatusError)
                else str(exc)
            )
            raise ExternalServiceError(f"Error looking up contact for {phone}: {detail}") from exc

    return SmsDirectory(
        lookup, _is_internal_contact, QUO_SERNIA_AI_PHONE_ID, QUO_SHARED_EXTERNAL_PHONE_ID
    )


async def resolve_sms_routing(
    phone: str, client: httpx.AsyncClient, conversation_id: str = ""
) -> SmsRouting | str:
    """Resolve a 1:1 send or return the agent's text error."""
    try:
        return await _sms_directory(client, conversation_id).single(phone)
    except (NotFoundError, ValidationError) as error:
        return f"Blocked: {error}"
    except ExternalServiceError as error:
        return str(error)


async def resolve_group_sms_routing(
    phones: list[str], client: httpx.AsyncClient, conversation_id: str = ""
) -> GroupSmsRouting | str:
    """No approval can override contact, unit or group membership restrictions."""
    try:
        return await _sms_directory(client, conversation_id).group(phones)
    except (NotFoundError, ValidationError) as error:
        return f"Blocked: {error}"
    except ExternalServiceError as error:
        return str(error)


async def deliver_sms(
    client: httpx.AsyncClient,
    phone: str | list[str],
    message: str,
    from_phone_id: str,
    line_name: str,
    conversation_id: str = "",
    tool_name: str = "send_sms",
    *,
    ctx: RunContext[SerniaDeps] | None = None,
) -> SmsResult | str:
    """Only a positive receipt for every part permits seeding hidden context."""
    recipients = (phone,) if isinstance(phone, str) else tuple(phone)
    # Existing scheduled jobs can contain longer texts. Their threshold
    # applies per part. Immediate and bulk sends retain the 1,000-char cap.
    delivery = SmsDelivery(
        client,
        recipients,
        from_phone_id,
        line_name,
        max_length=None if tool_name == "scheduled_sms" and ctx is None else SMS_MAX_LENGTH,
    )
    try:
        if ctx is not None:
            return await call_tool(ctx, delivery.quo_send_sms, to_phone=phone, message=message)
        # Scheduled and bulk operations own their routing, gates and timing.
        return await delivery.quo_send_sms(phone, message)
    except (ExternalServiceError, ValidationError) as error:
        log_tool_error(tool_name, error, conversation_id=conversation_id)
        return str(error)


def _sms_summary(receipt: SmsResult, group: bool) -> str:
    parts = f" ({receipt.parts_sent} parts)" if receipt.parts_sent > 1 else ""
    label = "Group message" if group else "Message"
    return f"{label} sent to {receipt.to_phone} from {receipt.line_name}.{parts}"


async def execute_sms(
    client: httpx.AsyncClient,
    phone: str | list[str],
    message: str,
    from_phone_id: str,
    line_name: str,
    conversation_id: str = "",
    tool_name: str = "send_sms",
) -> str:
    """Direct adapter used for each independently approved bulk notification."""
    result = await deliver_sms(
        client, phone, message, from_phone_id, line_name, conversation_id, tool_name
    )
    return (
        result
        if isinstance(result, str)
        else _sms_summary(result, isinstance(phone, list) and len(phone) > 1)
    )


# ---------------------------------------------------------------------------
# Retrieval tool implementations (standalone for testability)
# ---------------------------------------------------------------------------


def _build_phone_map(contacts: list[dict]) -> dict[str, str]:
    """Build phone→display_name map from a list of Quo contacts.

    Includes property-unit prefix for tenants (e.g. "659-03 Robin Castillo"),
    unless the name already contains the prefix.
    """
    phone_map: dict[str, str] = {}
    for c in contacts:
        first = c.get("defaultFields", {}).get("firstName", "")
        last = c.get("defaultFields", {}).get("lastName", "")
        name = f"{first} {last}".strip() or "Unknown"
        unit_info = _get_contact_unit(c)
        if unit_info:
            prop, unit = unit_info
            prefix = f"{prop}-{unit}"
            if prefix not in name:
                name = f"{prefix} {name}"
        for pn in c.get("defaultFields", {}).get("phoneNumbers", []) or []:
            val = pn.get("value") if isinstance(pn, dict) else pn
            if val:
                phone_map[val] = name
    return phone_map


def _contact_reads(client: httpx.AsyncClient) -> QuoContactReads:
    return QuoContactReads(
        client=client,
        contacts=get_all_contacts,
        fuzzy=fuzzy_filter_json,
        phone_map=_build_phone_map,
        timestamp=threads._ts,
        call_tool_name="get_call_details",
        trace_context=logfire.suppress_instrumentation,
    )


async def search_contacts_impl(
    client: httpx.AsyncClient,
    query: str,
) -> str:
    """Core implementation of contact search (no RunContext dependency)."""
    return await _contact_reads(client).quo_search_contacts(query)


async def _fetch_group_thread_from_events_table(
    conv_id: str,
    max_results: int,
) -> list[dict]:
    """Pull group-thread activities for a conversation from our local
    ``open_phone_events`` table (populated by OpenPhone webhooks).

    Returns a list of activity dicts with the same shape used by the rest of
    this module (``_kind`` ∈ {"message", "call"}, ``createdAt``, ``text``,
    ``from``, ``to``, ``direction``, ``id``). Items are oldest → newest, with
    duplicate webhook deliveries deduped by underlying message/call ID.
    """
    from sqlalchemy import select

    from api.src.database.database import AsyncSessionFactory
    from api.src.open_phone.models import OpenPhoneEvent

    async with AsyncSessionFactory() as session:
        rows = (
            (
                await session.execute(
                    select(OpenPhoneEvent)
                    .where(OpenPhoneEvent.conversation_id == conv_id)
                    .where(
                        OpenPhoneEvent.event_type.in_(
                            [
                                "message.received",
                                "message.delivered",
                                "call.completed",
                            ]
                        )
                    )
                    .order_by(OpenPhoneEvent.event_timestamp.asc())
                    # Over-fetch: webhooks deliver duplicates and a single call/msg
                    # often lands as multiple rows. We dedup below.
                    .limit(max_results * 4)
                )
            )
            .scalars()
            .all()
        )

    seen: set[str] = set()
    activities: list[dict] = []
    for r in rows:
        obj = (r.event_data or {}).get("data") or {}
        obj = obj.get("object") or {}
        msg_id = obj.get("id") or r.event_id
        if msg_id in seen:
            continue
        seen.add(msg_id)
        is_call = r.event_type.startswith("call.")
        to_phones = [p for p in (r.to_number or "").split(",") if p]
        activities.append(
            {
                "_kind": "call" if is_call else "message",
                "id": msg_id,
                "conversationId": conv_id,
                "createdAt": r.event_timestamp.isoformat() if r.event_timestamp else "",
                "text": r.message_text,
                "from": r.from_number,
                "to": to_phones,
                "direction": obj.get("direction"),
                "duration": obj.get("duration"),
                "status": obj.get("status"),
            }
        )
    # Most recent N
    return activities[-max_results:]


async def _history_events(conversation_id: str, max_results: int) -> list[dict]:
    try:
        return await _fetch_group_thread_from_events_table(conversation_id, max_results=max_results)
    except Exception:
        logfire.exception(
            "group thread: db fetch failed, falling back to lastActivityId", conv_id=conversation_id
        )
        return []


async def _find_group_conversation(
    client: httpx.AsyncClient, participants: list[str], phone_number_id: str | None = None
) -> dict | None:
    return await threads._find_group_conversation(
        client,
        participants,
        phone_number_id,
        lines=(QUO_SHARED_EXTERNAL_PHONE_ID, QUO_SERNIA_AI_PHONE_ID),
    )


def _thread_reads(client: httpx.AsyncClient) -> threads.QuoThreads:
    return threads.QuoThreads(
        client,
        get_all_contacts,
        _build_phone_map,
        _find_group_conversation,
        QUO_SHARED_EXTERNAL_PHONE_ID,
        QUO_SERNIA_AI_PHONE_ID,
        QUO_INTERNAL_COMPANY,
        events=_history_events,
        trace_context=logfire.suppress_instrumentation,
        clock=lambda: datetime.now(UTC),
    )


async def list_active_threads_impl(
    client: httpx.AsyncClient, max_results: int = 20, updated_after_days: int | None = None
) -> str:
    return await _thread_reads(client).quo_list_active_sms_threads(max_results, updated_after_days)


async def get_thread_messages_impl(
    client: httpx.AsyncClient,
    phone_number: str | list[str],
    max_results: int = 20,
    inbox: Literal["team", "ai"] | None = None,
) -> str:
    return await _thread_reads(client).quo_get_thread_messages(phone_number, max_results, inbox)


async def get_call_details_impl(
    client: httpx.AsyncClient,
    call_id: str,
    transcript_max_chars: int = 4000,
) -> str:
    """Fetch a Quo call's summary AND transcript in one call, rendered as
    markdown. Pairs with the ``Call ID`` surfaced by ``list_active_sms_threads``
    and ``get_thread_messages``.

    Summary at the top, transcript below. Transcript is truncated at
    ``transcript_max_chars`` (default 4000 chars) — the caller can pass a
    larger value when they need the full text.
    """
    return await _contact_reads(client).quo_get_call_details(call_id, transcript_max_chars)


# ---------------------------------------------------------------------------
# SMS conversation seeding — inject hidden context for reply handling
# ---------------------------------------------------------------------------


async def _seed_sms_conversation(
    phone: str,
    outbound_text: str,
    context: str,
    conv_id: str | None = None,
    contact_identifier: str | None = None,
) -> None:
    """Seed the recipient's AI SMS conversation with hidden context.

    Creates or appends to the conversation so that when the recipient
    replies via SMS, the AI agent has context about why the message was sent.

    Defaults to the recipient's 1:1 ``ai_sms_from_{digits}`` conversation.
    Group sends pass an explicit ``conv_id`` (``ai_sms_group_{CN...}``) so
    the context lands in the conversation the AI SMS trigger loads when a
    group member replies.
    """
    from api.src.agent_conversations.identity import AGENT_NAME, TRIGGER_BOT_ID
    from api.src.agent_conversations.models import (
        get_conversation_messages,
        save_agent_conversation,
    )
    from api.src.database.database import AsyncSessionFactory

    if conv_id is None:
        digits = re.sub(r"\D", "", phone)
        conv_id = f"ai_sms_from_{digits}"
    if contact_identifier is None:
        contact_identifier = phone

    async with AsyncSessionFactory() as session:
        # Load existing conversation (if any) so we append, not overwrite
        existing = await get_conversation_messages(
            conv_id,
            clerk_user_id=None,
            session=session,
        )

        seed: list[ModelMessage] = [
            ModelRequest(
                parts=[
                    UserPromptPart(content=f"[Context — not visible to SMS recipient: {context}]"),
                ]
            ),
            ModelResponse(
                parts=[
                    TextPart(content=outbound_text),
                ]
            ),
        ]

        messages = existing + seed

        await save_agent_conversation(
            session=session,
            conversation_id=conv_id,
            agent_name=AGENT_NAME,
            messages=messages,
            clerk_user_id=TRIGGER_BOT_ID,
            metadata={"trigger_source": "ai_sms", "seeded_from_tool": True},
            modality="sms",
            contact_identifier=contact_identifier,
        )
    logfire.info(
        "sms conversation seeded with context",
        conv_id=conv_id,
        phone=phone,
        context_length=len(context),
    )


# ---------------------------------------------------------------------------
# Quo contacts
# ---------------------------------------------------------------------------


def _contact_error(response: httpx.Response) -> str:
    return f"Failed to create contact (HTTP {response.status_code}): {response.text[:500]}"


async def _get_contact_by_id(client: httpx.AsyncClient, contact_id: str) -> dict:
    """Fetch a single contact by ID from Quo. Raises on error."""
    resp = await client.get(f"/v1/contacts/{contact_id}")
    resp.raise_for_status()
    return resp.json()["data"]


# ---------------------------------------------------------------------------
# Build the toolset
# ---------------------------------------------------------------------------


def _build_quo_client() -> httpx.AsyncClient:
    # Shared rate-limited transport keeps the agent's bursty parallel reads
    # (contact cache + per-conversation message/call fan-out) under OpenPhone's
    # per-key rate limit. This client also backs the FastMCP-bridged tools.
    from api.src.open_phone.rate_limit import build_rate_limited_transport

    api_key = os.environ.get("QUO_API_KEY_PORTFOLIO", "")
    if not api_key:
        logfire.warn("QUO_API_KEY_PORTFOLIO not set — Quo tools will fail at runtime")
    return httpx.AsyncClient(
        base_url="https://api.openphone.com",
        headers={"Authorization": api_key},
        timeout=30,
        transport=build_rate_limited_transport(),
    )


class _AgentTask(tasks.NewTask):
    # Keep the tool's flat task arguments. The source belongs to the inbox
    # review, never the provider payload or the shared MCP schema.
    source_message_id: str | None = Field(default=None, exclude=True)


def _build_quo_toolset():
    spec = _fetch_and_patch_spec()
    client = _build_quo_client()

    # --- MCP toolset (read ops + contact writes) ---
    mcp_server = FastMCP.from_openapi(
        openapi_spec=spec,
        client=client,
        name="quo",
        route_maps=[RouteMap(pattern=r"^/v1/webhooks", mcp_type=MCPType.EXCLUDE)],
    )
    mcp_base = MCPToolset[SerniaDeps](mcp_server)

    # Keep only curated tools (drops sendMessage, listContacts + low-value lookups).
    mcp_filtered = mcp_base.filtered(
        filter_func=lambda _ctx, tool_def: tool_def.name in _KEEP_TOOLS,
    )

    # Approval gate on contact-write tools.
    mcp_toolset = mcp_filtered.approval_required(
        approval_required_func=lambda _ctx, tool_def, _args: tool_def.name in _MCP_WRITE_TOOLS,
    )

    # --- Custom tools (search_contacts + SMS tools) ---
    custom_toolset = FunctionToolset[SerniaDeps]()

    task_tools = tasks.TaskTools(client)

    @custom_toolset.tool
    async def list_tasks(
        ctx: RunContext[SerniaDeps], max_results: tasks.PageSize = 25, page_token: str | None = None
    ) -> dict:
        """List one page of Quo tasks, including task IDs and the next page token."""
        return await call_tool(
            ctx, task_tools.quo_list_tasks, max_results=max_results, page_token=page_token
        )

    @custom_toolset.tool
    async def get_task(ctx: RunContext[SerniaDeps], task_id: tasks.TaskId) -> dict:
        """Read a Quo task by its TK ID, including current title and description."""
        return await call_tool(ctx, task_tools.quo_get_task, task_id=task_id)

    @custom_toolset.tool
    async def create_task(ctx: RunContext[SerniaDeps], task: _AgentTask) -> dict:
        """Create a task when the user chooses Quo. Omit link IDs for an organization-wide task.

        Scheduled inbox checks only: source_message_id identifies the original Gmail message
        or Quo activity for duplicate prevention. It does not set the task's link.
        """
        return await call_tool(ctx, task_tools.quo_create_task, task=task)

    @custom_toolset.tool
    async def update_task(
        ctx: RunContext[SerniaDeps], task_id: tasks.TaskId, change: tasks.TaskChange
    ) -> dict:
        """Update one aspect of a Quo task per call. For text edits supply both title and
        description, reading the task first to preserve whichever field the user wants to keep.
        """
        return await call_tool(ctx, task_tools.quo_update_task, task_id=task_id, change=change)

    @custom_toolset.tool(requires_approval=True)
    async def delete_task(ctx: RunContext[SerniaDeps], task_id: tasks.TaskId) -> str:
        """Delete a Quo task by its TK ID after human approval."""
        return await call_tool(ctx, task_tools.quo_delete_task, task_id=task_id)

    @custom_toolset.tool
    async def search_contacts(
        ctx: RunContext[SerniaDeps],
        query: str,
    ) -> str:
        """Search Quo contacts by name, phone number, or company.

        Uses fuzzy matching so slight typos still return results.
        Returns the top matching contacts as JSON.

        Args:
            query: Search term — a name, phone number, or company name.
        """
        return await call_tool(ctx, _contact_reads(client).quo_search_contacts, query=query)

    # ------------------------------------------------------------------
    # send_sms — unified SMS with conditional approval
    # ------------------------------------------------------------------

    @custom_toolset.tool
    async def send_sms(
        ctx: RunContext[SerniaDeps],
        to: str | list[str],
        message: str,
        context: str = "",
        include_chat_link: bool = False,
    ) -> str:
        """Send an SMS to one Quo contact, or a GROUP text to several.

        Automatically determines routing based on the recipient(s):
        - Internal (Sernia Capital LLC) → sends from AI direct line, no approval.
        - External (tenants, vendors) → sends from shared team number, requires approval.

        **Group texts**: pass a list of 2-10 phone numbers to start ONE shared
        thread — all recipients see the message and each other's replies (and
        each other's phone numbers). An all-internal group sends from the AI
        line with no approval, and when members reply, you respond in the
        same group thread. An all-external group sends from the shared team
        number and requires approval. Two deterministic blocks that approval
        cannot override: internal and external contacts can NEVER be mixed
        in one group, and tenants from DIFFERENT units can never share a
        group thread (roommates in the same unit are fine).
        To message multiple people SEPARATELY (private 1:1 threads), call
        this tool once per recipient instead.

        Max 1000 chars — messages over this limit are rejected (shorten/summarize
        and retry). Messages over 500 chars are auto-split into multiple texts.

        Args:
            to: Recipient phone number in E.164 format (e.g. "+14125551234"),
                or a list of 2-10 numbers for a group text (one shared thread).
            message: The text message body to send (max 1000 chars).
            include_chat_link: Set true to append the current conversation's review URL
                for an internal recipient or team group. Leave that URL out of message.
            context: Optional hidden context about why this message is being sent.
                Not included in the SMS — saved to each recipient's conversation
                history so the AI has context if they reply later.
        """
        require_if_selected(ctx, "quo_send_sms")
        logfire.info("send_sms called", message_length=len(message))

        recipients = [to] if isinstance(to, str) else to
        if ctx.deps.sms_reply_recipients and {re.sub(r"\D", "", p) for p in recipients} == {
            re.sub(r"\D", "", p) for p in ctx.deps.sms_reply_recipients
        }:
            logfire.info("send_sms: current thread reply deferred to final response")
            return (
                "No SMS sent: your final response is automatically delivered to this "
                "SMS thread. Put your reply in the final response instead of calling "
                "send_sms for these recipients."
            )

        if include_chat_link:
            link = team_links.team_url(team_links.chat_path(ctx.deps.conversation_id))
            message = f"{message.rstrip()}\n\nReview: {link}"

        # Gate: message length — carriers (e.g. AT&T) reject long messages.
        if len(message) > SMS_MAX_LENGTH:
            return (
                f"Blocked: message is {len(message)} chars (max {SMS_MAX_LENGTH}). "
                "Please shorten or summarize the message and try again."
            )

        # Normalize: a 1-element list is just a 1:1 send.
        if isinstance(to, list) and len(to) == 1:
            to = to[0]

        if ctx.tool_call_approved:
            # Re-evaluate the contact and group gates after the approval delay.
            invalidate_contact_cache()

        # ---- Group send path ----
        if isinstance(to, list):
            group = await resolve_group_sms_routing(to, client, ctx.deps.conversation_id)
            if isinstance(group, str):
                return group

            # Conditional approval: any external recipient requires HITL.
            if include_chat_link and group.has_external:
                return "Blocked: include_chat_link is for internal team recipients."
            if not review_sms(ctx, group.all_internal):
                return "Blocked: the approved SMS group changed lines. Review the recipients again."
            if group.has_external and not ctx.tool_call_approved:
                raise ApprovalRequired()

            logfire.info(
                "send_sms sending group",
                to=group.phones,
                names=group.recipient_names,
                all_internal=group.all_internal,
                from_phone_id=group.from_phone_id,
            )

            send_result = await deliver_sms(
                client,
                group.phones,
                message,
                group.from_phone_id,
                group.line_name,
                ctx.deps.conversation_id,
                ctx=ctx,
            )
            if isinstance(send_result, str):
                return send_result

            # Seed the GROUP conversation with hidden context: look up the
            # Quo conversation the send created/reused so the seed lands in
            # the ``ai_sms_group_{CN...}`` conversation the AI SMS trigger
            # loads when a group member replies. Retries briefly — a freshly
            # created conversation can lag in /v1/conversations. No 1:1
            # fallback: the group trigger never reads ``ai_sms_from_*``
            # conversations, so seeding them would silently lose the context.
            if context:
                try:
                    import asyncio

                    conv = None
                    for delay in (0, 2, 4):
                        if delay:
                            await asyncio.sleep(delay)
                        conv = await _find_group_conversation(
                            client, group.phones, group.from_phone_id
                        )
                        if conv and conv.get("id"):
                            break
                    if conv and conv.get("id"):
                        await _seed_sms_conversation(
                            group.phones[0],
                            message,
                            context,
                            conv_id=f"ai_sms_group_{conv['id']}",
                            contact_identifier=",".join(sorted(group.phones)),
                        )
                    else:
                        logfire.warn(
                            "send_sms: group conversation not found after send — "
                            "context NOT seeded",
                            phones=group.phones,
                        )
                except Exception:
                    logfire.exception("send_sms: failed to seed group conversation")

            named = ", ".join(
                f"{name} ({phone})"
                for name, phone in zip(group.recipient_names, group.phones, strict=True)
            )
            return f"Group message sent to {named} from {group.line_name} (one shared thread)."

        # ---- Single-recipient path ----
        routing = await resolve_sms_routing(to, client, ctx.deps.conversation_id)
        if isinstance(routing, str):
            return routing

        # Conditional approval: external recipients require HITL
        if include_chat_link and not routing.is_internal:
            return "Blocked: include_chat_link is for internal team recipients."
        if not review_sms(ctx, routing.is_internal):
            return "Blocked: the approved SMS contact changed lines. Review the recipient again."
        if not routing.is_internal and not ctx.tool_call_approved:
            raise ApprovalRequired()

        logfire.info(
            "send_sms sending",
            to=to,
            name=routing.contact_name,
            is_internal=routing.is_internal,
            from_phone_id=routing.from_phone_id,
        )

        send_result = await deliver_sms(
            client,
            to,
            message,
            routing.from_phone_id,
            routing.line_name,
            ctx.deps.conversation_id,
            ctx=ctx,
        )
        if isinstance(send_result, str):
            return send_result

        # Seed recipient's AI SMS conversation with hidden context
        if context:
            try:
                await _seed_sms_conversation(to, message, context)
            except Exception:
                logfire.exception("send_sms: failed to seed conversation", to=to)

        return _sms_summary(send_result, group=False)

    # ------------------------------------------------------------------
    # mass_text_tenants — per-unit sharding, requires HITL
    # ------------------------------------------------------------------

    @custom_toolset.tool(requires_approval=True)
    async def mass_text_tenants(
        ctx: RunContext[SerniaDeps],
        message: str,
        properties: list[str],
        units: list[str] | None = None,
        include_inactive: bool = False,
    ) -> str:
        """Send the same SMS to all CURRENT tenants in one or more properties.

        Automatically finds matching tenants from the contact list, groups
        by (Property, Unit #), and sends one SMS per unit group. Roommates
        in the same unit share ONE group text thread (they see each other's
        replies); different units are isolated from each other so tenants
        never see another unit's contact info.

        By default this targets only tenants with a **currently-active lease**
        (Lease Start Date <= today <= Lease End Date). Leads, prospects, and
        future / past tenants are excluded — they should never receive
        building-wide tenant notices. Set ``include_inactive=True`` only when
        you explicitly intend to reach non-active contacts too (e.g. texting
        incoming tenants whose lease hasn't started yet).

        Max 1000 chars — messages over this limit are rejected (shorten/summarize
        and retry). Messages over 500 chars are auto-split into multiple texts.

        Args:
            message: The text message body to send to all matching tenants (max 1000 chars).
            properties: Property names to target (e.g. ["320"] or ["320", "400"]).
            units: Optional unit filter within those properties. None = all units.
            include_inactive: When True, also message contacts without a
                currently-active lease (leads, future/past tenants). Defaults
                to False — active-lease tenants only.
        """
        logfire.info(
            "mass_text_tenants called",
            properties=properties,
            units=units,
            include_inactive=include_inactive,
            message_length=len(message),
        )

        # Gate: message length — carriers (e.g. AT&T) reject long messages.
        if len(message) > SMS_MAX_LENGTH:
            return (
                f"Blocked: message is {len(message)} chars (max {SMS_MAX_LENGTH}). "
                "Please shorten or summarize the message and try again."
            )

        contacts = await get_all_contacts(client)
        grouped = _filter_tenants_by_property_unit(
            contacts, properties, units, active_only=not include_inactive
        )

        if not grouped:
            unit_desc = f" units {units}" if units else ""
            lease_desc = "" if include_inactive else " with an active lease"
            return f"No tenants{lease_desc} found matching properties {properties}{unit_desc}."

        results: list[str] = []
        failures: list[str] = []

        for (prop, unit), group_contacts in sorted(grouped.items()):
            phones = []
            names = []
            for c in group_contacts:
                phone_numbers = c.get("defaultFields", {}).get("phoneNumbers", [])
                if phone_numbers:
                    phones.append(phone_numbers[0].get("value"))
                    names.append(_contact_display_name(c, phone_numbers[0].get("value", "")))

            if not phones:
                failures.append(f"{prop} Unit {unit}: no phone numbers")
                continue

            # Roommates in a unit share one group thread; a solo tenant gets a
            # 1:1 send. Units larger than the API's per-message recipient cap
            # (never expected in practice) fall back to individual sends.
            if 1 < len(phones) <= GROUP_SMS_MAX_RECIPIENTS:
                batches: list[str | list[str]] = [phones]
            else:
                batches = list(phones)

            unit_sent = 0
            for batch in batches:
                result = await execute_sms(
                    client,
                    batch,
                    message,
                    QUO_SHARED_EXTERNAL_PHONE_ID,
                    "Sernia Capital Team",
                    ctx.deps.conversation_id,
                    tool_name="mass_text_tenants",
                )
                if result.startswith(("Message sent", "Group message sent")):
                    unit_sent += len(batch) if isinstance(batch, list) else 1
                else:
                    batch_desc = ", ".join(batch) if isinstance(batch, list) else batch
                    failures.append(f"{prop} Unit {unit} ({batch_desc}): {result}")

            if unit_sent:
                recipient_desc = ", ".join(names)
                thread_note = " — one group thread" if unit_sent > 1 else ""
                results.append(
                    f"{prop} Unit {unit} ({unit_sent} recipient{'s' if unit_sent != 1 else ''}: {recipient_desc}{thread_note})"
                )

        parts: list[str] = []
        if results:
            parts.append(
                f"Sent {len(results)} message{'s' if len(results) != 1 else ''}: {'; '.join(results)}."
            )
        if failures:
            parts.append(f"Failed: {'; '.join(failures)}.")
        return " ".join(parts)

    # ------------------------------------------------------------------
    # list_active_sms_threads — mirrors the Quo active inbox
    # ------------------------------------------------------------------

    @custom_toolset.tool
    async def list_active_sms_threads(
        ctx: RunContext[SerniaDeps],
        max_results: int = 20,
        updated_after_days: int | None = None,
    ) -> str:
        """List active conversation threads across the shared team and AI lines.

        Includes internal task replies on the AI line and tenant/vendor threads
        on the shared line. Each result labels its inbox. Done threads are
        excluded; absence here alone does not prove missing history.

        Mirrors the Quo active inbox — returns all non-done threads, enriched
        with contact names and sorted by most recent activity. Each thread's
        snippet shows whichever activity is most recent: an SMS or a call.
        Call snippets include the Call ID — pass it to ``get_call_details`` to
        read the summary + transcript.

        Every "Last activity" timestamp is annotated with its age (e.g.
        ``· 3 days ago``). Threads with no activity for over 30 days are
        prefixed ``⚠️ STALE`` — a thread stays "active" until someone marks it
        done in Quo, so an old dormant thread can still appear here. Treat a
        STALE thread's newest message as history, NOT a new report.

        For recurring / scheduled inbox sweeps, pass ``updated_after_days``
        (e.g. 7) so you only see recently-active threads and never re-surface a
        year-old message as if it just came in.

        Args:
            max_results: Max threads to return (default 20).
            updated_after_days: Optional — only include threads updated within
                this many days. Omit for all active threads (matches Quo inbox);
                set it for scheduled checks to exclude dormant threads.
        """
        return await call_tool(
            ctx,
            _thread_reads(client).quo_list_active_sms_threads,
            max_results=max_results,
            updated_after_days=updated_after_days,
        )

    # ------------------------------------------------------------------
    # get_thread_messages — enriched listMessages for a phone number
    # ------------------------------------------------------------------

    @custom_toolset.tool
    async def get_call_details(
        ctx: RunContext[SerniaDeps],
        call_id: str,
        transcript_max_chars: int = 4000,
    ) -> str:
        """Fetch a Quo call's summary AND transcript in one call, rendered as
        markdown (summary on top, transcript below). Use this with the Call ID
        surfaced by ``list_active_sms_threads`` or ``get_thread_messages``.

        Args:
            call_id: The Quo call ID (``AC...``).
            transcript_max_chars: Max characters of transcript dialogue to
                include (default 4000). Pass a larger value when you need the
                full transcript of a long call.
        """
        return await call_tool(
            ctx,
            _contact_reads(client).quo_get_call_details,
            call_id=call_id,
            transcript_max_chars=transcript_max_chars,
        )

    @custom_toolset.tool
    async def get_thread_messages(
        ctx: RunContext[SerniaDeps],
        phone_number: str | list[str],
        max_results: int = 20,
        inbox: Literal["team", "ai"] | None = None,
    ) -> str:
        """Get the recent thread (SMS + calls) with a specific phone number, OR
        a group thread by passing a list of phone numbers.

        Returns SMS messages and calls interleaved in chronological order with
        contact names enriched. Each line's timestamp is annotated with its age
        (e.g. ``· 1 year ago``) — always check it before acting: an old message
        is history, not a new report, even when its wording says "this morning".
        Call entries include the Call ID — pass it to ``get_call_details`` to
        read the call's summary + transcript.

        **1:1 line selection**: internal Sernia Capital LLC contacts (including
        Peppino and the shared team contact) are read on the AI Intern line.
        Other contacts are read on the tenant-facing shared team line.
        A shared team phone number is one participant, not a group of staff.

        **Group threads** (multiple phones): reads recent group messages from
        Quo, checking conversationId on every result. Falls back to local
        webhook history if unavailable; partial context is explicitly labeled.
        Use ``list_active_sms_threads`` to discover group participants.

        Args:
            phone_number: A single phone in E.164 (1:1 thread) OR a list of
                phones (group thread).
            inbox: Optional explicit line ("team" or "ai"), as labeled by the
                inbox listing. Omit for automatic internal/external routing
                (groups search both). Use to inspect older history on another line.
            max_results: Max items per type to return per participant
                (default 20 messages + 20 calls). Capped at 100 — OpenPhone's
                per-page limit; higher values are clamped to 100.
        """
        return await call_tool(
            ctx,
            _thread_reads(client).quo_get_thread_messages,
            phone_number=phone_number,
            max_results=max_results,
            inbox=inbox,
        )

    # ------------------------------------------------------------------
    # create_contact — replaces MCP createContact_v1
    # ------------------------------------------------------------------

    @custom_toolset.tool
    async def create_contact(
        ctx: RunContext[SerniaDeps],
        first_name: str,
        last_name: str,
        company: str | None = None,
        role: str | None = None,
        phone_numbers: list[PhoneNumber] | None = None,
        emails: list[Email] | None = None,
        tags: list[str] | None = None,
        custom_fields: list[CustomField] | None = None,
    ) -> str:
        """Create a new Quo contact. An internal company requires approval because
        its numbers may gain SMS access to Sernia AI. Use the actual company.

        Args:
            first_name: Contact's first name.
            last_name: Contact's last name.
            company: Company name.
            role: Role or type (e.g. "Tenant", "Lead", "Vendor").
            phone_numbers: Phone numbers. Each needs a value in E.164 format (e.g. "+14125551234").
            emails: Email addresses.
            tags: Tags to apply (e.g. ["Insurance", "Vendor"]). Maps to the Tags multi-select field.
            custom_fields: Additional custom fields as [{key, value}] objects.
                Use getContactCustomFields_v1 to look up field keys.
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
        if contact.needs_review(QUO_INTERNAL_COMPANY) and not ctx.tool_call_approved:
            raise ApprovalRequired()
        writer = ContactWrites(
            client,
            invalidate_contact_cache,
            QUO_INTERNAL_COMPANY,
            ctx.tool_call_approved,
            _contact_error,
        )
        return await call_tool(ctx, writer.quo_create_contact, contact=contact)

    # ------------------------------------------------------------------
    # update_contact — safe read-merge-write (replaces MCP updateContactById_v1)
    # ------------------------------------------------------------------

    @custom_toolset.tool
    async def update_contact(
        ctx: RunContext[SerniaDeps],
        id: str,
        first_name: str | None = None,
        last_name: str | None = None,
        company: str | None = None,
        role: str | None = None,
        phone_numbers: list[PhoneNumber] | None = None,
        emails: list[Email] | None = None,
        tags: list[str] | None = None,
        custom_fields: list[CustomField] | None = None,
    ) -> str:
        """Update a Quo contact. Only the fields you provide are changed; all
        other fields are preserved (safe read-merge-write). Requires approval.

        Args:
            id: The Quo contact ID to update.
            first_name: New first name, or omit to keep existing.
            last_name: New last name, or omit to keep existing.
            company: New company, or omit to keep existing.
            role: New role, or omit to keep existing.
            phone_numbers: Full list of phone numbers. Replaces all when provided.
            emails: Full list of emails. Replaces all when provided.
            tags: Tags to set (e.g. ["Insurance"]). Replaces all tags when provided.
            custom_fields: Additional custom fields as [{key, value}] objects.
                Only the fields you include are updated; others are preserved.
        """
        if not ctx.tool_call_approved:
            raise ApprovalRequired()

        # Fetch current contact (read-merge-write)
        try:
            existing = await _get_contact_by_id(client, id)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return f"Contact {id} not found."
            raise

        payload = _build_contact_payload(
            first_name=first_name,
            last_name=last_name,
            company=company,
            role=role,
            phone_numbers=phone_numbers,
            emails=emails,
            tags=tags,
            custom_fields=custom_fields,
            existing=existing,
        )
        resp = await client.patch(f"/v1/contacts/{id}", json=payload)

        if resp.status_code in (200, 201):
            invalidate_contact_cache()
            updated = resp.json().get("data", {})
            df = updated.get("defaultFields", {})
            name = f"{df.get('firstName', '')} {df.get('lastName', '')}".strip()
            return f"Contact updated: {name} ({id})"

        return f"Failed to update contact (HTTP {resp.status_code}): {resp.text[:500]}"

    return CombinedToolset(toolsets=[mcp_toolset, custom_toolset])


quo_toolset = _build_quo_toolset()
