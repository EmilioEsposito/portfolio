"""Resume general-agent approvals and preserve its delivery/failure behavior.

Imported only after the shared router selects a general-agent conversation from
stored metadata. Zillow approvals never enter this module.
"""

import asyncio

from clerk_backend_api import User
from fastapi import HTTPException
from pydantic_ai import capture_run_messages
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolReturnPart
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.agent_conversations.auth import _display_name, _sernia_email
from api.src.agent_conversations.errors import LLMAPIError
from api.src.agent_conversations.hitl import (
    ApprovalDecision,
    extract_tool_results,
    resume_with_approvals,
)
from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import (
    AgentConversation,
    extract_pending_approval_from_messages,
    save_agent_conversation,
)
from api.src.agent_conversations.run_state import SMS_APPROVAL_KEY, WEB_APPROVAL_KEY
from api.src.agent_conversations.schemas import ApprovalRequest
from api.src.sernia_ai.agent_messaging.approval import receipt_model, reply_context
from api.src.sernia_ai.approval_claims import (
    RESUME_TIMEOUT_SECONDS,
    Decision,
    claim_conversation_decision,
    end_failed_decision,
)
from api.src.sernia_ai.config import WORKSPACE_PATH
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.general_agent import sernia_agent
from api.src.sernia_ai.model_config import resolve_active_run_kwargs
from api.src.sernia_ai.runs import finalize_run, save_failed_run


async def approve_general_conversation(
    conversation_id: str,
    body: ApprovalRequest,
    *,
    decisions: list[ApprovalDecision],
    conv: AgentConversation | None,
    user: User,
    session: AsyncSession,
):
    clerk_user_id = user.id
    user_name = _display_name(user)
    reply_to = None
    if conv and conv.modality == "sms" and conv.metadata_:
        reply_to = conv.metadata_.get("trigger_group_participants") or conv.metadata_.get(
            "trigger_phone"
        )

    metadata = (conv.metadata_ or {}) if conv else {}
    deps = SerniaDeps(
        db_session=session,
        conversation_id=conversation_id,
        user_identifier=clerk_user_id,
        user_name=user_name,
        user_email=_sernia_email(user),
        modality="sms" if reply_to else "web_chat",
        workspace_path=WORKSPACE_PATH,
        relay_request=reply_context(metadata),
        relay_targets=metadata.get("relay_targets") or {},
        sms_reply_recipients=([reply_to] if isinstance(reply_to, str) else reply_to or []),
    )

    claim = await claim_conversation_decision(
        session,
        conversation_id,
        [d.tool_call_id for d in decisions],
        sms=bool(reply_to),
        deny_all=all(not d.approved for d in decisions),
        denied_ids={d.tool_call_id for d in decisions if not d.approved},
        edits={
            d.tool_call_id: d.override_args for d in decisions if d.approved and d.override_args
        },
    )
    if claim.retired_files_only and not body.user_message:
        # Nothing left to execute. Close the exact legacy batch without
        # restarting the scheduled check, running a model or invoking tools.
        output = "File changes denied. No changes were made."
        denied = {d.tool_call_id: d.denial_reason or "Denied by user" for d in decisions}
        returns = ModelRequest(
            parts=[
                ToolReturnPart(
                    item["tool_name"],
                    denied[item["tool_call_id"]],
                    item["tool_call_id"],
                    outcome="denied",
                )
                for item in extract_pending_approval_from_messages(claim.messages)
            ]
        )
        await save_agent_conversation(
            session,
            conversation_id,
            AGENT_NAME,
            [*claim.messages, returns, ModelResponse(parts=[TextPart(output)])],
            clerk_user_id=clerk_user_id,
            metadata={
                SMS_APPROVAL_KEY if reply_to else WEB_APPROVAL_KEY: None,
                "scheduled_inbox_review": None,
            },
            expected_decision_id=claim.id,
        )
        return {
            "conversation_id": conversation_id,
            "output": output,
            "pending": [],
            "tool_results": denied,
            "status": "completed",
            "decisions": [{"tool_call_id": key, "approved": False} for key in denied],
        }
    return await resume_general_decision(
        deps,
        decisions,
        clerk_user_id=clerk_user_id,
        notify_user_id=clerk_user_id,
        trigger_source="api/sernia-ai/approve",
        claim=claim,
        user_message=body.user_message,
    )


async def resume_general_decision(
    deps: SerniaDeps,
    decisions: list[ApprovalDecision],
    *,
    clerk_user_id: str,
    trigger_source: str,
    claim: Decision,
    notify_user_id: str | None = None,
    user_message: str | None = None,
):
    conversation_id = deps.conversation_id
    if claim.inbox_sms_internal is not None:
        deps.scheduled_inbox = True
        deps.inbox_sms_internal = claim.inbox_sms_internal
    captured_messages = None
    try:
        async with asyncio.timeout(RESUME_TIMEOUT_SECONDS):
            # Keep normal validation, idempotency and persistence. Confirm a
            # single Relay action using exactly the receipt returned by the tool.
            if (
                not user_message
                and deps.modality == "web_chat"
                and len(decisions) == 1
                and decisions[0].approved
                and decisions[0].tool_call_id in deps.relay_targets
            ):
                run_kwargs = {"model": receipt_model(decisions[0].tool_call_id)}
            else:
                run_kwargs = await resolve_active_run_kwargs()
            with capture_run_messages() as captured_messages:
                result = await resume_with_approvals(
                    agent=sernia_agent,
                    conversation_id=conversation_id,
                    decisions=decisions,
                    deps=deps,
                    messages=claim.messages,
                    deferred=claim.deferred,
                    metadata={"trigger_source": trigger_source},
                    user_message=user_message,
                    **run_kwargs,
                )

        # Save the approval result (tool outputs + agent follow-up) and deliver
        # it through the shared pipeline. For a conversation that lives in an
        # SMS thread, `deps.sms_reply_recipients` (set above from the
        # conversation's trigger metadata) sends the agent's answer back into
        # that thread — the group, not just the original sender.
        outcome = await finalize_run(
            result,
            deps=deps,
            clerk_user_id=clerk_user_id,
            notify_user_id=notify_user_id,
            metadata={SMS_APPROVAL_KEY if deps.sms_reply_recipients else WEB_APPROVAL_KEY: None},
            expected_decision_id=claim.id,
        )
        if not outcome.persisted:
            raise HTTPException(
                503,
                "The decision result could not be saved. The action may have run. Check it before retrying.",
            )
        pending = outcome.pending
        tool_results = extract_tool_results(result)

        return {
            "conversation_id": conversation_id,
            "output": result.output if isinstance(result.output, str) else None,
            "pending": pending,
            "tool_results": tool_results,
            "status": "pending_approval" if pending else "completed",
            "decisions": [
                {"tool_call_id": d.tool_call_id, "approved": d.approved} for d in decisions
            ],
        }
    except Exception as error:
        if not isinstance(error, (HTTPException, ValueError)):
            await save_failed_run(
                captured_messages,
                conversation_id=conversation_id,
                clerk_user_id=clerk_user_id,
                llm_error=isinstance(error, LLMAPIError),
                expected_decision_id=claim.id,
            )
        await end_failed_decision(conversation_id, claim.id)
        raise
