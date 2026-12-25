"""
Shared HITL (Human-in-the-Loop) utilities for all agents.

Agent-agnostic helpers for extracting pending approvals and resuming
agents with approval decisions. Used by sernia_agent.
"""

import dataclasses
import json
from dataclasses import dataclass

import logfire
from pydantic_ai import (
    Agent,
    AgentRunResult,
    Conversation,
    DeferredToolRequests,
    DeferredToolResults,
    ToolApproved,
    ToolDenied,
)
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryFeedbackPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import KnownModelName, Model
from pydantic_ai.settings import ModelSettings

from api.src.agent_conversations.models import extract_pending_approval_from_messages


def extract_tool_results(result: AgentRunResult) -> dict[str, str]:
    """
    Extract tool return values from an agent result's new messages.

    Returns a dict mapping tool_call_id → result string for each
    ToolReturnPart in the new messages produced by the run.
    """
    from pydantic_ai.messages import ModelRequest, ToolReturnPart
    from pydantic_core import to_jsonable_python

    tool_results: dict[str, str] = {}
    for msg in result.new_messages():
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, ToolReturnPart):
                    # This JSON endpoint bypasses the streaming UI adapter.
                    # Respect the same tool-result visibility here.
                    if part.ui_visibility in {"private", "redacted"}:
                        continue
                    content = part.content
                    if not isinstance(content, str):
                        try:
                            content = json.dumps(to_jsonable_python(content))
                        except Exception:
                            content = str(content)
                    tool_results[part.tool_call_id] = content
    return tool_results


def extract_pending_approvals(result: AgentRunResult) -> list[dict]:
    """
    Extract all pending approval info from an agent result.

    Returns empty list if no approvals are pending, otherwise returns list of:
    {
        "tool_call_id": str,
        "tool_name": str,
        "args": dict,
    }
    """
    if not isinstance(result.output, DeferredToolRequests):
        return []

    if not result.output.approvals:
        return []

    return [
        {
            "tool_call_id": approval.tool_call_id,
            "tool_name": approval.tool_name,
            "args": json.loads(approval.args) if isinstance(approval.args, str) else approval.args,
        }
        for approval in result.output.approvals
    ]


def extract_pending_approval(result: AgentRunResult) -> dict | None:
    """
    Extract first pending approval from an agent result.
    Thin wrapper for backward compatibility.
    """
    approvals = extract_pending_approvals(result)
    return approvals[0] if approvals else None


@dataclass
class ApprovalDecision:
    """A single approval/denial decision for a tool call."""

    tool_call_id: str
    approved: bool
    override_args: dict | None = None
    denial_reason: str | None = None


async def resume_with_approvals(
    agent: Agent,
    conversation_id: str,
    decisions: list[ApprovalDecision],
    deps: object,
    messages: list[ModelMessage],
    metadata: dict | None = None,
    user_message: str | None = None,
    model: Model | KnownModelName | str | None = None,
    model_settings: ModelSettings | None = None,
    deferred: DeferredToolRequests | None = None,
) -> AgentRunResult:
    """
    Resume a paused agent with approval decisions. Agent-agnostic.

    Args:
        agent: The PydanticAI agent to resume
        conversation_id: ID of the conversation to resume
        decisions: List of approval decisions for pending tool calls
        deps: Agent-specific deps object
        messages: Exact authorized snapshot captured when claiming the pending calls.
        user_message: Optional user-typed message to include as a real user turn
            alongside the tool return parts. PydanticAI bundles this with the
            ToolReturnParts into a single ModelRequest (see CallToolsNode), so
            it persists in history as a normal UserPromptPart. Use this for
            "deny with feedback" flows where the user wants their reply stored
            as a regular message, not just as a tool-denial reason.
        model, model_settings: Optional per-run overrides forwarded to
            agent.run(). Callers needing model switching (e.g. Sernia AI's
            DB-backed model picker) pass these to override the Agent's
            construction-time defaults.
    """
    if not messages:
        raise ValueError(f"No conversation found with ID: {conversation_id}")

    # PydanticAI's override_args REPLACES the full args dict, so partial
    # overrides (e.g. just {"message": "edited"}) would drop other required
    # fields like "to". Merge each override onto the pending call's original
    # args, then rewrite the ToolCallPart in history so:
    #   1. validation passes (all required fields present)
    #   2. persisted history reflects what actually ran (the UI shows the
    #      overridden args, not the superseded original)
    pending_args_by_id = {
        p["tool_call_id"]: p["args"] or {} for p in extract_pending_approval_from_messages(messages)
    }

    overrides_by_id: dict[str, dict] = {}
    approvals_dict = {}
    for decision in decisions:
        if decision.approved:
            if decision.override_args:
                original = pending_args_by_id.get(decision.tool_call_id, {})
                overrides_by_id[decision.tool_call_id] = {**original, **decision.override_args}
            approvals_dict[decision.tool_call_id] = ToolApproved()
        else:
            approvals_dict[decision.tool_call_id] = ToolDenied(
                decision.denial_reason or "Denied by user"
            )

    if overrides_by_id:
        messages = _apply_arg_overrides(messages, overrides_by_id)

    deferred_results = (
        deferred.build_results(approvals=approvals_dict)
        if deferred
        else DeferredToolResults(approvals=approvals_dict)
    )

    run_overrides: dict = {}
    if model is not None:
        run_overrides["model"] = model
    if model_settings is not None:
        run_overrides["model_settings"] = model_settings

    result = await agent.run(
        user_prompt=user_message,
        # Each run starts with a fresh usage budget. Persisted usage is
        # cumulative and must never be charged again on approval.
        conversation=Conversation(
            messages=messages,
            conversation_id=conversation_id,
            deferred_tool_requests=deferred,
        ),
        deferred_tool_results=deferred_results,
        deps=deps,
        metadata=metadata,
        **run_overrides,
    )

    _log_tool_retries(result, conversation_id=conversation_id)

    return result


def _log_tool_retries(result: AgentRunResult, *, conversation_id: str) -> None:
    """Surface silent tool validation failures from an agent run.

    PydanticAI sends a tool-arg ValidationError back to the model as a retry,
    so a failed approval (e.g. override_args missing a required field) looks
    like success at the HTTP layer. Log them so they show up in logfire.

    A retry that answers a tool call is that call's ``ToolReturnPart`` with
    ``outcome='retried'``; one that answers no call (output validation) is a
    ``RetryFeedbackPart``. pydantic-ai 1.x used one ``RetryPromptPart`` for both.
    """
    for msg in result.new_messages():
        if not isinstance(msg, ModelRequest):
            continue
        for part in msg.parts:
            if isinstance(part, ToolReturnPart) and part.outcome == "retried":
                tool_name, tool_call_id = part.tool_name, part.tool_call_id
            elif isinstance(part, RetryFeedbackPart):
                tool_name, tool_call_id = None, None
            else:
                continue
            logfire.warn(
                "tool call retry triggered after approval",
                conversation_id=conversation_id,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                content=part.content,
            )


def _apply_arg_overrides(
    messages: list[ModelMessage],
    overrides_by_id: dict[str, dict],
) -> list[ModelMessage]:
    """Return a new message list with ToolCallPart.args replaced for the given tool_call_ids.

    Args are stored as a JSON string on ToolCallPart — keep that shape.
    """
    patched: list[ModelMessage] = []
    for msg in messages:
        if isinstance(msg, ModelResponse):
            new_parts = []
            mutated = False
            for part in msg.parts:
                if isinstance(part, ToolCallPart) and part.tool_call_id in overrides_by_id:
                    new_args = overrides_by_id[part.tool_call_id]
                    new_parts.append(dataclasses.replace(part, args=json.dumps(new_args)))
                    mutated = True
                else:
                    new_parts.append(part)
            patched.append(dataclasses.replace(msg, parts=new_parts) if mutated else msg)
        else:
            patched.append(msg)
    return patched
