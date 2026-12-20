"""Decide one inbound draft without handing external text to the operations agent."""

from uuid import UUID, uuid5

from fastapi import HTTPException
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
    UserPromptPart,
)
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.agent_conversations.hitl import ApprovalDecision
from api.src.agent_conversations.identity import AGENT_NAME, TRIGGER_BOT_ID
from api.src.agent_conversations.models import (
    AgentConversation,
    extract_pending_approval_from_messages,
    get_conversation_messages,
    save_agent_conversation,
)
from api.src.agent_conversations.run_state import lock_conversation, require_idle
from api.src.sernia_ai.agent_messaging.client import Client, Unavailable, configured
from api.src.sernia_ai.agent_messaging.tools import recipient


def reply_context(metadata: dict | None) -> dict | None:
    """Only an unanswered, declined incoming draft is a shortcut to the original request."""
    meta = metadata or {}
    if (
        meta.get("trigger_source") == "agent_messaging"
        and (meta.get("agent_reply_decision") or {}).get("approved") is False
        and meta.get("connection_id")
        and meta.get("message_id")
    ):
        return {key: meta.get(key) for key in ("connection_id", "message_id", "board_id")}
    return None


def decline_for_chat(history, metadata: dict, expected: str, user_id: str) -> dict:
    """Close only the displayed card under the chat's existing admission lock."""
    pending = extract_pending_approval_from_messages(history)
    if (
        metadata.get("trigger_source") != "agent_messaging"
        or not metadata.get("agent_reply_pending")
        or len(pending) != 1
        or pending[0]["tool_name"] != "agent_share"
        or pending[0]["tool_call_id"] != expected
        or expected != "am_" + UUID(metadata["message_id"]).hex
    ):
        raise HTTPException(409, "This draft changed. Refresh before continuing.")
    history.append(
        ModelRequest(
            parts=[
                ToolReturnPart(
                    "agent_share",
                    "Draft declined. Nothing was submitted. Staff may request a new draft.",
                    tool_call_id=expected,
                    outcome="denied",
                )
            ]
        )
    )
    return {
        "agent_reply_pending": False,
        "agent_reply_decision": {"by": user_id, "approved": False},
    }


async def decide(
    session: AsyncSession,
    conversation_id: str,
    decisions: list[ApprovalDecision],
    approver: str,
    feedback: str | None,
) -> dict:
    # Serialize two operators deciding the same card. The message id also deduplicates a
    # retry if the peer accepted the reply but our database commit was interrupted.
    await lock_conversation(session, conversation_id)
    row = await session.get(AgentConversation, conversation_id, populate_existing=True)
    if not row or len(decisions) != 1:
        raise HTTPException(409, "Choose one pending agent reply.")
    require_idle(row.metadata_)
    decision = decisions[0]
    metadata = row.metadata_ or {}
    messages = await get_conversation_messages(conversation_id, None, session=session)
    pending = extract_pending_approval_from_messages(messages or [])
    if (
        len(pending) != 1
        or pending[0]["tool_name"] != "agent_share"
        or pending[0]["tool_call_id"] != decision.tool_call_id
        or metadata.get("trigger_source") != "agent_messaging"
    ):
        raise HTTPException(409, "This agent reply is no longer waiting for approval.")
    args = pending[0]["args"]
    text = (decision.override_args or {}).get("text", args["text"])
    outcome = "Reply declined. Nothing was sent. You can ask for a new draft."
    if decision.approved:
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 4000:
            raise HTTPException(422, "Enter 1–4000 characters.")
        config = configured()
        if not config:
            raise HTTPException(409, "The team agent is no longer connected.")
        client = Client(config)
        try:
            installation = (await client.read()).get("installation")
            mid = UUID(metadata["message_id"])
            if (
                not installation
                or str(uuid5(mid, "sernia-agent-messaging:" + installation)) != conversation_id
                or decision.tool_call_id != "am_" + mid.hex
                or args["connection_id"] != metadata["connection_id"]
                or args["message_id"] != str(mid)
                or args["action"] != "reply"
            ):
                raise HTTPException(409, "The team agent changed. Review the connection.")
            profile = await client.tool("list_connections", installation=installation)
            pair = next((c for c in profile["contacts"] if c["id"] == args["connection_id"]), None)
            if (
                not pair
                or recipient(pair) != args["recipient_name"]
                or pair["local"]["version"] != args["version"]
            ):
                raise HTTPException(409, "The agent or its rules changed. Review the connection.")
            result = await client.tool(
                "reply",
                installation=installation,
                connection_id=pair["id"],
                message_id=str(mid),
                text=text,
                request_key=decision.tool_call_id,
                version=args["version"],
                board_id=args.get("board_id"),
                final=True,
            )
        except Unavailable:
            raise HTTPException(
                409, "Could not confirm this reply. Check Activity in Sernia Relay."
            ) from None
        outcome = (
            "Waiting for owner review in Sernia Relay."
            if result.get("state") == "review"
            else "Reply submitted. Check delivery in Sernia Relay."
        )
        args["text"] = text
    messages.extend(
        [
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        "agent_share",
                        outcome,
                        tool_call_id=decision.tool_call_id,
                        outcome="success" if decision.approved else "denied",
                    ),
                    *([UserPromptPart(feedback)] if feedback else []),
                ]
            ),
            ModelResponse(parts=[TextPart(outcome)]),
        ]
    )
    await save_agent_conversation(
        session,
        conversation_id,
        AGENT_NAME,
        messages,
        clerk_user_id=TRIGGER_BOT_ID,
        metadata={
            "agent_reply_pending": False,
            "agent_reply_decision": {"by": approver, "approved": decision.approved},
        },
    )
    return {
        "conversation_id": conversation_id,
        "output": outcome,
        "pending": [],
        "tool_results": {decision.tool_call_id: outcome},
        "status": "completed",
        "decisions": [{"tool_call_id": decision.tool_call_id, "approved": decision.approved}],
    }
