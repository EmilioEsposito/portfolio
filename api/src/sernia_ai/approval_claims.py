"""Claim an exact pending batch before resuming any general agent tool.

The existing conversation metadata carries this claim through worker restarts.
The short transaction ends before any model, provider or approval side effect.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import logfire
from fastapi import HTTPException
from pydantic_ai import DeferredToolRequests
from pydantic_ai.messages import ModelMessage
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import (
    AgentConversation,
    conversation_snapshot,
    extract_pending_approval_from_messages,
)
from api.src.agent_conversations.run_state import (
    SMS_APPROVAL_KEY,
    WEB_APPROVAL_KEY,
    claim_expired,
    lock_conversation,
    public_run,
    require_idle,
)
from api.src.database.database import AsyncSessionFactory
from api.src.sernia_ai.knowledge import database_knowledge

RESUME_TIMEOUT_SECONDS = 15 * 60


@dataclass(frozen=True)
class Decision:
    id: str
    messages: list[ModelMessage]
    # None for a human run. A scheduled review can have zero or more SMS calls.
    inbox_sms_internal: dict[str, bool] | None = None
    deferred: DeferredToolRequests | None = None
    retired_files_only: bool = False


async def claim_conversation_decision(
    session: AsyncSession,
    conversation_id: str,
    ids: list[str],
    *,
    sms: bool,
    expected_ref: str | None = None,
    deny_all: bool = False,
    denied_ids: set[str] | None = None,
    edits: dict[str, dict] | None = None,
) -> Decision:
    """Web and SMS compete for the same stored call set before either can execute it."""
    try:
        await lock_conversation(session, conversation_id)
        conv = await session.get(
            AgentConversation, conversation_id, with_for_update=True, populate_existing=True
        )
        if conv is None or conv.agent_name != AGENT_NAME:
            raise HTTPException(404, "Conversation not found")
        meta = conv.metadata_ or {}
        require_idle(meta)
        run = public_run(meta)
        # A later, freshly issued SMS offer can follow a failed web turn
        # on the same SMS thread. An interrupted web checkpoint alone is
        # never an approval request.
        offer = meta.get(SMS_APPROVAL_KEY) or {}
        from_sms = sms and offer.get("ref") and offer.get("call_ids") == ids
        if run and run["status"] != "completed" and not from_sms:
            raise HTTPException(409, "This run did not finish with an approval request.")
        key = SMS_APPROVAL_KEY if sms else WEB_APPROVAL_KEY
        state = meta.get(key) or {}
        messages, deferred = await conversation_snapshot(session, conv)
        pending = extract_pending_approval_from_messages(messages)
        current = [p["tool_call_id"] for p in pending]
        already_claimed = state.get("claimed") and sorted(state["call_ids"]) == sorted(ids)
        # A worker may die after an external effect. Web review can close that
        # round by denying it once the bounded resume has ended, never by replay.
        closing_interrupted = deny_all and claim_expired(state)
        if already_claimed and not closing_interrupted:
            raise HTTPException(
                409,
                "The previous decision was interrupted. Verify the result, then deny all actions to close this request.",
            )
        if (
            not ids
            or len(ids) != len(set(ids))
            or sorted(ids) != sorted(current)
            or (
                deferred and sorted(ids) != sorted(call.tool_call_id for call in deferred.approvals)
            )
            or (expected_ref and (state.get("ref") != expected_ref or state.get("call_ids") != ids))
        ):
            raise HTTPException(
                409,
                "This approval has changed or has already been submitted. Reload the conversation.",
            )
        # Old reviews can still be closed, but never authorize a retired file
        # writer. Validate the actual call names under lock, before claiming.
        retired = {
            item["tool_call_id"]
            for item in pending
            if item["tool_name"].startswith("workspace_") and database_knowledge()
        }
        if retired and not deny_all and not retired.issubset(denied_ids or set()):
            raise HTTPException(
                409,
                "Workspace files are retired. Deny those changes and use Knowledge to edit documents.",
            )
        # Only message text is editable on a review card. Reject any change to
        # identity, recipients, contact fields, task IDs or approved side effects.
        for item in pending:
            changed = (edits or {}).get(item["tool_call_id"])
            if changed and not _valid_message_edit(item, changed):
                raise HTTPException(422, "Only the displayed message body can be edited.")
        decision_id = uuid4().hex
        started_at = datetime.now(UTC)
        expires_at = started_at + timedelta(seconds=RESUME_TIMEOUT_SECONDS + 60)
        conv.metadata_ = {
            **meta,
            key: {
                **state,
                "call_ids": ids,
                "denied_ids": sorted(denied_ids or ()),
                "claimed": True,
                "started_at": started_at.isoformat(),
                "decision_id": decision_id,
                "expires_at": expires_at.isoformat(),
            },
        }
        await session.commit()
    except BaseException:
        await session.rollback()
        raise
    inbox_sms = meta.get("scheduled_inbox_review")
    # Pending checks saved before the policy only paused external SMS.
    if (
        "scheduled_inbox_review" not in meta
        and meta.get("trigger_source") == "scheduled_check"
        and not run
    ):
        inbox_sms = {
            item["tool_call_id"]: False
            for item in pending
            if item["tool_name"] in {"quo_send_sms", "schedule_sms"}
        }
    return Decision(decision_id, messages, inbox_sms, deferred, retired == set(ids))


async def end_failed_decision(conversation_id: str, decision_id: str) -> None:
    """Expire a claim whose resume has stopped, so nobody waits out its lease. Never raises.

    The claim stays: its calls may have run, so they can be closed but never
    approved again. Without this every later message and decision is refused
    as "already in progress" for up to 16 minutes, with nothing in progress.
    """
    try:
        async with AsyncSessionFactory() as session:
            await lock_conversation(session, conversation_id)
            conv = await session.get(AgentConversation, conversation_id, with_for_update=True)
            meta = (conv.metadata_ or {}) if conv else {}
            for key in (WEB_APPROVAL_KEY, SMS_APPROVAL_KEY):
                claim = meta.get(key) or {}
                if claim.get("decision_id") == decision_id:
                    expired = {**claim, "expires_at": datetime.now(UTC).isoformat()}
                    conv.metadata_ = {**meta, key: expired}
                    await session.commit()
                    return
    except Exception:
        logfire.exception("sernia approve: claim not ended", conversation_id=conversation_id)


def _valid_message_edit(item: dict, changed: dict) -> bool:
    """Same fields as the web client's approval-edits.ts."""
    args = item.get("args") or {}
    if not all(isinstance(value, str) for value in changed.values()):
        return False
    if item["tool_name"] == "agent_share":
        return set(changed) == {"text"} and isinstance(args.get("text"), str)
    if isinstance(args.get("message"), str):
        return set(changed) == {"message"}
    if isinstance(args.get("body"), str):
        return set(changed) == (
            {"body", "body_html"} if (args.get("body_html") or "").strip() else {"body"}
        )
    return False
