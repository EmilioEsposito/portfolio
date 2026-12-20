"""Opt individual general-agent reads into an in-process FastMCP transport.

The agent keeps its native names, argument validators, descriptions and deferred
capabilities. Only dispatch changes. Never import the HTTP server here: it has
a different caller, tool list, approval mechanism and lifetime.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, TypeVar, get_type_hints

from pydantic_ai import RunContext

from api.src.sernia_ai.deps import SerniaDeps

T = TypeVar("T")

# Names on the MCP side. Only code may opt a tool into this list.
READS = frozenset(
    {
        "clickup_get_maintenance_field_options",
        "clickup_get_tasks",
        "clickup_list_lists",
        "clickup_list_members",
        "clickup_search_tasks",
        "list_message_templates",
        "quo_get_call_details",
        "quo_get_task",
        "quo_list_tasks",
        "quo_search_contacts",
        "rental_listing_history",
        "rental_listing_zillow_ad_read",
        "rental_listings_read",
        "showings_read",
    }
)


def configured_reads(value: str) -> frozenset[str]:
    selected = frozenset(name.strip() for name in value.split(",") if name.strip())
    if not selected <= READS:
        raise ValueError("SERNIA_AI_LOCAL_MCP_TOOLS contains an unsupported tool")
    return selected


ENABLED = configured_reads(os.getenv("SERNIA_AI_LOCAL_MCP_TOOLS", ""))


async def call_read(
    ctx: RunContext[SerniaDeps],
    read: Callable[..., Awaitable[T]],
    **arguments: Any,
) -> T:
    """Only the selected callable is available on this invocation's private server."""
    name = read.__name__
    if name not in READS:
        raise ValueError("Unsupported local MCP tool")
    if name not in ENABLED:
        return await read(**arguments)

    # Trusted run deps are set by the authenticated team route or an authorized
    # SMS/automation runner, including on resume. Identity never comes from tool
    # arguments. Only workspace-wide reads are eligible, no delegated mailboxes.
    deps = ctx.deps if ctx is not None else None
    if (
        not isinstance(deps, SerniaDeps)
        or not (deps.conversation_id or "").strip()
        or not (deps.user_identifier or "").strip()
        or not re.fullmatch(r"[^@\s]+@serniacapital\.com", deps.user_email or "", re.IGNORECASE)
    ):
        raise PermissionError("Local MCP requires an authorized Sernia run")

    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from pydantic_ai.mcp import MCPToolset

    # MCP serializes exceptions to text. Keep the original on this call only,
    # so the existing error/approval middleware sees the same exception type,
    # and provider details do not appear in a second FastMCP traceback.
    failure: Exception | None = None

    @wraps(read)
    async def invoke(**kwargs: Any) -> T:
        nonlocal failure
        try:
            return await read(**kwargs)
        except Exception as exc:
            failure = exc
            raise ToolError("Local Sernia read failed") from None

    invoke.__annotations__ = get_type_hints(read, include_extras=True)
    server = FastMCP("sernia-agent-read")
    server.tool(invoke)
    # A fresh in-memory client never shares another run's caller or tool cache.
    # Surface service errors to ErrorLoggingToolset, without a model retry.
    async with MCPToolset(server, tool_error_behavior="error") as local:
        try:
            return await local.direct_call_tool(name, arguments)
        except ToolError:
            if failure is not None:
                raise failure from None
            raise
