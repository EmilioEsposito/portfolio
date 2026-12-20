"""Real SMS trigger, deferred tool, stored history and web/SMS contention. Providers are mocked."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import delete

from api.src.agent_conversations.models import AgentConversation, save_agent_conversation
from api.src.database.database import AsyncSessionFactory
from api.src.sernia_ai import conversation_handler, runs
from api.src.sernia_ai import sms_approvals as approvals
from api.src.sernia_ai.tools import clickup_tools
from api.src.sernia_ai.triggers import ai_sms_event_trigger as trigger

PHONE = "+14125550165"
AI = "+14125550166"
CALL = {"tool_name": "clickup_delete_task", "args": {"task_id": "demo123"}, "tool_call_id": "c1"}


def event(text, at):
    return {
        "event_id": str(uuid4()),
        "conversation_id": "CNtest",
        "from_number": PHONE,
        "to_number": AI,
        "message_text": text,
        "event_data": {"data": {"object": {"id": str(uuid4()), "createdAt": at.isoformat()}}},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["Y", "yEs"])
async def test_direct_sms_pause_and_resume(monkeypatch, text):
    """From signed-webhook payload through model, notification, exact reply and execution."""
    conv_id = "ai_sms_from_" + PHONE[1:]
    calls = []

    def model(messages, info):
        if any(
            getattr(part, "tool_name", None) == "clickup_delete_task"
            and part.part_kind == "tool-return"
            for msg in messages
            for part in msg.parts
        ):
            return ModelResponse(parts=[TextPart("Task deleted.")])
        return ModelResponse(parts=[ToolCallPart(**CALL)])

    agent = Agent(FunctionModel(model), output_type=[str, DeferredToolRequests])

    @agent.tool_plain(requires_approval=True)
    def clickup_delete_task(task_id: str) -> str:
        calls.append(task_id)
        return "Deleted"

    for module in [runs, conversation_handler]:
        monkeypatch.setattr(module, "sernia_agent", agent)
        monkeypatch.setattr(module, "resolve_active_run_kwargs", AsyncMock(return_value={}))
    monkeypatch.setattr(runs, "create_logged_task", lambda coro, **kwargs: coro.close())
    send = AsyncMock()
    monkeypatch.setattr(runs, "send_sms_reply", send)
    monkeypatch.setattr(trigger, "_fetch_sms_thread", AsyncMock(return_value=[]))
    monkeypatch.setattr(trigger, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(
        trigger,
        "_verify_internal_contact",
        AsyncMock(return_value={"defaultFields": {"firstName": "Operator"}}),
    )
    monkeypatch.setattr(
        "api.src.open_phone.service.get_ai_phone_number", AsyncMock(return_value=AI)
    )
    monkeypatch.setattr(trigger, "_is_ai_sms_rate_limited", lambda _: False)
    monkeypatch.setattr(
        approvals,
        "get_contact_by_slug",
        AsyncMock(return_value=SimpleNamespace(phone_number=PHONE)),
    )
    read = AsyncMock()
    monkeypatch.setattr(approvals, "_fetch_group_messages", read)
    now = datetime.now(UTC)
    try:
        await trigger.handle_ai_sms_event(event("Delete the task", now))
        prompt = send.await_args.args[1]
        assert "Delete ClickUp task demo123?" in prompt and "Reply with just Y or Yes" in prompt
        assert calls == []
        for correction in ["yes please", "No", "Y!", " yes ", "Cancel that"]:
            await trigger.handle_ai_sms_event(event(correction, now))
            assert send.await_args.args == (PHONE, prompt)
        read.assert_not_awaited()
        previous = {
            "id": "ACprompt",
            "direction": "outgoing",
            "from": AI,
            "text": prompt,
            "createdAt": now.isoformat(),
        }
        inbound = event(text, now + timedelta(seconds=1))
        # Another alert in this thread, or a reply queued before the prompt, cannot approve.
        read.return_value = [
            dict(previous, text="Can you check on this?"),
            inbound["event_data"]["data"]["object"],
        ]
        await trigger.handle_ai_sms_event(inbound)
        stale = event(text, now - timedelta(seconds=1))
        read.return_value = [previous, stale["event_data"]["data"]["object"]]
        await trigger.handle_ai_sms_event(stale)
        assert calls == []
        read.side_effect = [[previous], [previous, inbound["event_data"]["data"]["object"]]]
        await trigger.handle_ai_sms_event(inbound)
        assert calls == ["demo123"]
        assert send.await_args.args == (PHONE, "Task deleted.")
    finally:
        async with AsyncSessionFactory() as session:
            await session.execute(delete(AgentConversation).where(AgentConversation.id == conv_id))
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("sms", [False, True])
async def test_concurrent_decisions_cannot_both_claim(sms):
    cid = f"test-sms-{uuid4()}"
    from api.src.agent_conversations.run_state import WEB_APPROVAL_KEY

    key = approvals.STATE_KEY if sms else WEB_APPROVAL_KEY
    state = approvals.new_sms_approval([CALL]) if sms else {}
    async with AsyncSessionFactory() as session:
        await save_agent_conversation(
            session,
            cid,
            "sernia",
            [ModelResponse(parts=[ToolCallPart(**CALL)])],
            modality="sms" if sms else "web_chat",
            metadata={key: state},
        )

    async def claim(ref):
        async with AsyncSessionFactory() as session:
            return await approvals.claim_conversation_decision(
                session, cid, ["c1"], sms=sms, expected_ref=ref
            )

    try:
        with pytest.raises(HTTPException, match="409"):
            await claim("obsolete")
        async with AsyncSessionFactory() as session:
            for ids in ([], ["stale-id"], ["c1", "c1"]):
                with pytest.raises(HTTPException, match="409"):
                    await approvals.claim_conversation_decision(session, cid, ids, sms=sms)
        results = await asyncio.gather(claim(state.get("ref")), claim(None), return_exceptions=True)
        (winner,) = [result for result in results if not isinstance(result, Exception)]
        assert winner.messages[-1].parts[0].tool_call_id == "c1"
        assert [e.status_code for e in results if isinstance(e, HTTPException)] == [409]
        async with AsyncSessionFactory() as session:
            with pytest.raises(HTTPException, match="409"):
                await approvals.claim_conversation_decision(
                    session, cid, ["c1"], sms=sms, deny_all=True
                )
            assert not session.in_transaction()
            with pytest.raises(ValueError, match="superseded"):
                await save_agent_conversation(session, cid, "sernia", winner.messages)
            await session.rollback()
            row = await session.get(AgentConversation, cid)
            expired = datetime.now(UTC) - timedelta(seconds=1)
            row.metadata_ = {
                key: {
                    **row.metadata_[key],
                    "expires_at": expired.isoformat(),
                }
            }
            await session.commit()
            with pytest.raises(HTTPException, match="409"):
                await approvals.claim_conversation_decision(session, cid, ["c1"], sms=sms)
            closure = await approvals.claim_conversation_decision(
                session, cid, ["c1"], sms=sms, deny_all=True
            )
            with pytest.raises(ValueError, match="superseded"):
                await save_agent_conversation(
                    session, cid, "sernia", winner.messages, expected_decision_id=winner.id
                )
            await session.rollback()
            await save_agent_conversation(
                session,
                cid,
                "sernia",
                closure.messages,
                expected_decision_id=closure.id,
                metadata={key: None},
            )
    finally:
        async with AsyncSessionFactory() as session:
            await session.execute(delete(AgentConversation).where(AgentConversation.id == cid))
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "recipients,pending,state",
    [
        ([PHONE, AI], [CALL], {"ref": "a"}),
        ([AI], [CALL], {"ref": "a"}),
        ([PHONE], [CALL, CALL], {"ref": "a"}),
        ([PHONE], [CALL], {}),
        ([PHONE], [dict(CALL, args={"body": "x" * 500})], {"ref": "a"}),
        ([PHONE], [CALL], {"ref": "a", "web_review": True}),
    ],
)
async def test_review_link_when_sms_cannot_authorize(monkeypatch, recipients, pending, state):
    monkeypatch.setattr(
        approvals,
        "get_contact_by_slug",
        AsyncMock(return_value=SimpleNamespace(phone_number=PHONE)),
    )
    prompt, eligible = await approvals.approval_prompt("test", recipients, pending, state)
    assert not eligible and "/team/chat?id=test" in prompt and "Reply" not in prompt


@pytest.mark.asyncio
async def test_clickup_delete_accepts_no_content(monkeypatch):
    request = AsyncMock(return_value=httpx.Response(204))
    monkeypatch.setattr(clickup_tools, "_clickup_request", request)
    assert await clickup_tools.delete_task(None, "demo123") == "Task demo123 deleted."
    request.assert_awaited_once_with("DELETE", "/task/demo123")


@pytest.mark.asyncio
async def test_quo_rejection_is_reported_without_sending_more_parts(monkeypatch):
    from unittest.mock import Mock

    send = AsyncMock(return_value=httpx.Response(403))
    error = Mock()
    monkeypatch.setattr(runs, "send_message", send)
    monkeypatch.setattr(runs.logfire, "error", error)
    await runs.send_sms_reply(PHONE, "word " * 150)
    send.assert_awaited_once()
    error.assert_called_once_with("sernia run: SMS reply rejected", status_code=403)


@pytest.mark.parametrize(
    "args, edits, valid",
    [
        ({"body": "a"}, {"body": "b"}, True),
        ({"body": "a"}, {"body": "b", "to": ["other@example.invalid"]}, False),
        ({"body": "a", "body_html": "<p>a</p>"}, {"body": "b"}, False),
        ({"body": "a", "body_html": "<p>a</p>"}, {"body": "b", "body_html": "<p>b</p>"}, True),
        ({"message": "a"}, {"message": "b"}, True),
        ({"message": "a"}, {"message": "b", "to_phone_number": PHONE}, False),
        ({"message": "a"}, {"message": ["b"]}, False),
    ],
)
def test_only_message_edits_offered_by_the_review_card_are_accepted(args, edits, valid):
    from api.src.sernia_ai.approval_claims import _valid_message_edit

    assert _valid_message_edit({"tool_name": "send", "args": args}, edits) is valid
