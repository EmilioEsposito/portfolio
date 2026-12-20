"""Opt individual general-agent tools into an in-process FastMCP transport.

The agent keeps its native names, argument validators, descriptions and deferred
capabilities. Only dispatch changes. Never import the HTTP server here: it has
a different caller, tool list, approval mechanism and lifetime.
"""

from __future__ import annotations

import inspect
import logging
import os
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache
from typing import Any, TypeVar, get_type_hints

import logfire
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import TypeAdapter
from pydantic_ai import RunContext

from api.src.sernia_ai.deps import SerniaDeps

T = TypeVar("T")
_arguments = TypeAdapter(dict[str, Any])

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


# Deletion dispatches only after the client has consumed an approval.
TASK_WRITES = frozenset({"quo_create_task", "quo_update_task", "quo_delete_task"})
THREAD_READS = frozenset({"quo_get_thread_messages", "quo_list_active_sms_threads"})
CLICKUP_WRITES = frozenset(
    {"clickup_create_task", "clickup_update_task", "clickup_set_task_custom_field"}
)
GOOGLE_READS = frozenset(
    {
        "google_search_drive",
        "google_search_emails",
        "google_read_email",
        "google_read_email_thread",
        "google_read_doc",
        "google_read_sheet",
        "google_read_pdf",
        "google_list_calendar_events",
    }
)
GOOGLE_WRITES = frozenset({"google_save_email_draft", "google_send_email"})
ALLOWED = (
    GOOGLE_WRITES
    | GOOGLE_READS
    | READS
    | TASK_WRITES
    | THREAD_READS
    | CLICKUP_WRITES
    | {"quo_create_contact", "quo_send_sms", "read_resource", "send_templated_message"}
)


def configured_tools(value: str) -> frozenset[str]:
    selected = frozenset(name.strip() for name in value.split(",") if name.strip())
    if not selected <= ALLOWED:
        raise ValueError("SERNIA_AI_LOCAL_MCP_TOOLS contains an unsupported tool")
    return selected


ENABLED = configured_tools(os.getenv("SERNIA_AI_LOCAL_MCP_TOOLS", ""))


@dataclass(slots=True)
class _Invocation:
    """An operation bound to precisely one caller and one dispatch attempt."""

    operation: Callable[..., Awaitable[Any]]
    started: bool = False
    error: Exception | None = None


_invocation: ContextVar[_Invocation | None] = ContextVar("sernia_local_mcp", default=None)


@cache
def _server(definition: Callable[..., Awaitable[Any]]) -> FastMCP:
    """Cache the tool definition, never a bound method, provider client or run.

    FastMCP caches callables and their type adapters. A closure over a bound
    operation would keep its owner and exception tracebacks alive across runs.
    Only the public tool arguments enter the MCP schema.
    """
    name = definition.__name__
    if name not in ALLOWED or inspect.ismethod(definition) or "<locals>" in definition.__qualname__:
        raise ValueError("Expected a static Sernia tool definition")
    server = FastMCP("sernia-agent-tool")

    async def invoke(**kwargs: Any) -> dict[str, Any]:
        call = _invocation.get()
        if call is None or getattr(call.operation, "__func__", call.operation) is not definition:
            raise ToolError("No matching Sernia invocation")
        if call.started:
            raise ToolError("This Sernia call has already started")
        call.started = True
        try:
            # An explicit envelope preserves None, strings that look like JSON,
            # and provider objects whose only property is itself named result.
            return {"value": await call.operation(**kwargs)}
        except Exception as exc:
            # Do not expose provider errors to a second logger. The original
            # exception goes back to the agent's approval/error middleware.
            call.error = exc
            raise ToolError("Local Sernia tool failed", log_level=logging.DEBUG) from None

    hints = get_type_hints(definition, include_extras=True)
    parameters = [
        parameter.replace(annotation=hints[parameter.name])
        for parameter in inspect.signature(definition).parameters.values()
        if parameter.name != "self"
    ]
    invoke.__signature__ = inspect.Signature(parameters, return_annotation=dict[str, Any])
    invoke.__annotations__ = {**hints, "return": dict[str, Any]}
    server.tool(invoke, name=name, description=inspect.getdoc(definition))
    return server


def require_run(ctx: RunContext[SerniaDeps]) -> SerniaDeps:
    """Only authenticated team routes or authorized automation construct these dependencies."""
    deps = ctx.deps if ctx is not None else None
    if (
        not isinstance(deps, SerniaDeps)
        or not (deps.conversation_id or "").strip()
        or not (deps.user_identifier or "").strip()
        or not re.fullmatch(r"[^@\s]+@serniacapital\.com", deps.user_email or "", re.IGNORECASE)
    ):
        raise PermissionError("Local MCP requires an authorized Sernia run")

    return deps


def require_if_selected(ctx: RunContext[SerniaDeps], name: str) -> None:
    """Check before a caller performs a preflight such as a reply-header lookup."""
    if name in ENABLED:
        require_run(ctx)


@cache
def _result_adapter(definition: Callable[..., Awaitable[Any]]) -> TypeAdapter:
    # FastMCP returns a JSON value. Restore the Python contract callers rely
    # on, including nested models, typed tuples and explicit nulls.
    return TypeAdapter(get_type_hints(definition, include_extras=True)["return"])


async def call_tool(
    ctx: RunContext[SerniaDeps],
    tool: Callable[..., Awaitable[T]],
    **arguments: Any,
) -> T:
    """Dispatch to the selected FastMCP server in this task, without HTTP or a session."""
    name = tool.__name__
    if name not in ALLOWED:
        raise ValueError("Unsupported local MCP tool")
    if name not in ENABLED:
        return await tool(**arguments)
    require_run(ctx)
    definition = getattr(tool, "__func__", tool)
    server = _server(definition)
    returns = _result_adapter(definition)
    payload = _arguments.dump_python(arguments, mode="json", exclude_unset=True)
    call = _Invocation(tool)
    token = _invocation.set(call)
    try:
        result = await server.call_tool(name, payload)
        if result.is_error or result.structured_content is None:
            raise ToolError("Missing local Sernia result")
        logfire.info("Sernia local MCP completed {tool_name}", tool_name=name)
        return returns.validate_python(result.structured_content["value"])
    except ToolError:
        if call.error is not None:
            raise call.error from None
        raise
    finally:
        _invocation.reset(token)
        call.error = None
