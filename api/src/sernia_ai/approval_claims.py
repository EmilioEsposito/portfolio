"""Claim an exact pending batch before resuming any general agent tool.

The existing conversation metadata carries this claim through worker restarts.
The short transaction ends before any model, provider or approval side effect.
"""

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import (
    AgentConversation,
    extract_pending_approval_from_messages,
    get_conversation_messages,
)
from api.src.agent_conversations.run_state import WEB_APPROVAL_KEY, lock_conversation, require_idle

SMS_APPROVAL_KEY = "sms_approval"
RESUME_TIMEOUT_SECONDS = 15 * 60


async def claim_conversation_decision(
    session: AsyncSession,
    conversation_id: str,
    ids: list[str],
    *,
    sms: bool,
    expected_ref: str | None = None,
    deny_all: bool = False,
) -> None:
    """Web and SMS compete for the same stored call set before either can execute it."""
    await lock_conversation(session, conversation_id)
    conv = await session.get(
        AgentConversation, conversation_id, with_for_update=True, populate_existing=True
    )
    if conv is None or conv.agent_name != AGENT_NAME:
        await session.rollback()
        raise HTTPException(404, "Conversation not found")
    meta = conv.metadata_ or {}
    require_idle(meta)
    key = SMS_APPROVAL_KEY if sms else WEB_APPROVAL_KEY
    state = meta.get(key) or {}
    messages = await get_conversation_messages(conversation_id, session=session, retries=1)
    current = [p["tool_call_id"] for p in extract_pending_approval_from_messages(messages)]
    already_claimed = state.get("claimed") and sorted(state["call_ids"]) == sorted(ids)
    # A worker may die after an external effect. Web review can close that
    # round by denying it once the bounded resume has ended, never by replay.
    closing_interrupted = deny_all and claim_expired(state)
    if (
        not ids
        or len(ids) != len(set(ids))
        or sorted(ids) != sorted(current)
        or (already_claimed and not closing_interrupted)
        or (expected_ref and (state.get("ref") != expected_ref or state.get("call_ids") != ids))
    ):
        await session.rollback()
        raise HTTPException(409, "This approval has changed or has already been submitted.")
    expires_at = datetime.now(UTC) + timedelta(seconds=RESUME_TIMEOUT_SECONDS + 60)
    conv.metadata_ = {
        **meta,
        key: {
            **state,
            "call_ids": ids,
            "claimed": True,
            "expires_at": expires_at.isoformat(),
        },
    }
    await session.commit()


def claim_expired(state: dict) -> bool:
    return bool(
        state.get("expires_at") and datetime.fromisoformat(state["expires_at"]) < datetime.now(UTC)
    )
