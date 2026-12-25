"""Native store and index integration on the local Postgres test database."""

import json
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic_ai import Agent, DeferredToolRequests, UsageLimits
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import FunctionModel

from api.src.agent_conversations.hitl import ApprovalDecision, resume_with_approvals
from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import (
    AgentConversation,
    conversation_snapshot,
    delete_conversation,
    get_conversation_messages,
    list_user_conversations,
    pending_approvals,
    persist_agent_run_result,
    remove_conversation,
    save_agent_conversation,
)
from api.src.agent_conversations.run_state import RUN_KEY, WEB_APPROVAL_KEY
from api.src.agent_conversations.transcripts import save_transcript, transcript_store
from api.src.database.database import AsyncSessionFactory
from api.src.sernia_ai.approval_claims import claim_conversation_decision
from api.src.sernia_ai.tools.db_search_tools import search_conversations

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def cid():
    cid = f"transcript-{uuid4()}"
    yield cid
    async with AsyncSessionFactory() as session, session.begin():
        if row := await session.get(AgentConversation, cid):
            await remove_conversation(session, row)


async def test_visible_text_only_search_and_atomic_delete(cid):
    needle, hidden = f"Receipt-{cid}%_", f"secret-{cid}"
    messages = [
        ModelRequest(parts=[SystemPromptPart(hidden), UserPromptPart("First prompt")]),
        ModelResponse(
            parts=[ThinkingPart(hidden), ToolCallPart("knowledge_read", {"slug": hidden}, "a")]
        ),
        ModelRequest(parts=[ToolReturnPart("knowledge_read", hidden, "a")]),
        ModelResponse(parts=[TextPart("First reply")]),
        ModelRequest(parts=[UserPromptPart(["Another prompt", needle])]),
        ModelResponse(parts=[TextPart("Last reply")]),
    ]
    async with AsyncSessionFactory() as session:
        row = await save_agent_conversation(session, cid, AGENT_NAME, messages, "system:starter")
        transcript_id = row.transcript_id
        assert transcript_id and transcript_id != cid
        assert hidden not in (row.search_text + json.dumps(row.messages))
        assert needle in row.search_text and needle not in json.dumps(row.messages)
        assert await get_conversation_messages(cid, session=session) == messages
        store = await transcript_store(session)
        assert await store.load(transcript_id, scope="other") is None
        # Cancel a transaction between storing the transcript and indexing it.
        revision = (await store.load(transcript_id)).revision
        await save_transcript(session, transcript_id, messages[:1], usage=None, deferred=None)
        await session.rollback()
    async with AsyncSessionFactory() as session:
        store = await transcript_store(session)
        assert (await store.load(transcript_id)).revision == revision
        matches = await list_user_conversations(
            None, AGENT_NAME, query_text=needle.lower(), session=session
        )
        assert [m["conversation_id"] for m in matches] == [cid]
        assert needle in matches[0]["preview"]
        for miss in [hidden, f"{needle}%"]:
            assert not await list_user_conversations(
                None, AGENT_NAME, query_text=miss, session=session
            )
        assert cid in await search_conversations(None, needle.upper())
        assert "No conversations" in await search_conversations(None, hidden)
    await delete_conversation(cid)
    async with AsyncSessionFactory() as session:
        assert not await session.get(AgentConversation, cid)
        assert (await (await transcript_store(session)).load(transcript_id)) is None


async def test_checkpoint_then_terminal_save_without_losing_history(cid):
    history = [
        ModelRequest(parts=[UserPromptPart("Review")]),
        ModelResponse(parts=[ToolCallPart("record", {}, "pending")]),
    ]
    async with AsyncSessionFactory() as session:
        row = await save_agent_conversation(
            session,
            cid,
            AGENT_NAME,
            history,
            "system:starter",
            metadata={RUN_KEY: {"id": "request", "status": "running"}},
        )
        locator = row.transcript_id
        assert locator and (await (await transcript_store(session)).load(locator)) is None
        messages, deferred = await conversation_snapshot(session, row)
        assert messages == history and deferred is None
        with pytest.raises(ValueError, match="superseded"):
            await save_agent_conversation(
                session, cid, AGENT_NAME, history[:1], expected_run_id="outdated"
            )
        await session.rollback()
        row = await save_agent_conversation(
            session,
            cid,
            AGENT_NAME,
            history,
            "system:reviewer",
            metadata={RUN_KEY: {"id": "request", "status": "failed"}, "partial": True},
            expected_run_id="request",
        )
        assert row.transcript_id == locator and row.initiator_id == "system:starter"
        assert not await pending_approvals(session, [cid])
        repaired, _ = await conversation_snapshot(session, row)
        assert any(isinstance(p, ToolReturnPart) for m in repaired for p in m.parts)
        with pytest.raises(ValueError, match="finished"):
            await save_agent_conversation(
                session,
                cid,
                AGENT_NAME,
                history,
                expected_run_id="request",
                cost_last_run=1,
            )


async def test_native_approval_resumes_the_stored_batch_once_and_charges_each_run(cid):
    calls = []

    def model(history, info):
        if len(history) == 1:
            return ModelResponse(
                parts=[ToolCallPart("record", {"message": "original"}, "decision")],
                provider_details={"cost": 0.002},
            )
        return ModelResponse(parts=[TextPart("Recorded")], provider_details={"cost": 0.001})

    agent = Agent(FunctionModel(model), output_type=[str, DeferredToolRequests])

    @agent.tool_plain(requires_approval=True)
    def record(message: str) -> str:
        calls.append(message)
        return "Recorded"

    first = await agent.run("Review", usage_limits=UsageLimits(request_limit=1))
    assert isinstance(first.output, DeferredToolRequests)
    first.output.metadata = {"decision": {"scope": "synthetic"}}
    assert await persist_agent_run_result(first, cid, AGENT_NAME, "system:starter")
    async with AsyncSessionFactory() as session:
        assert (await pending_approvals(session, [cid]))[cid][0]["tool_name"] == "record"
        claim = await claim_conversation_decision(session, cid, ["decision"], sms=False)
        assert claim.deferred and claim.deferred.metadata == first.output.metadata
    second = await resume_with_approvals(
        agent,
        cid,
        [ApprovalDecision("decision", True, {"message": "edited"})],
        None,
        claim.messages,
        deferred=claim.deferred,
    )
    assert calls == ["edited"]
    assert first.usage.requests == second.usage.requests == 1
    assert await persist_agent_run_result(
        second,
        cid,
        AGENT_NAME,
        "system:reviewer",
        metadata={WEB_APPROVAL_KEY: None},
        expected_decision_id=claim.id,
    )
    async with AsyncSessionFactory() as session:
        row = await session.get(AgentConversation, cid)
        assert row.initiator_id == "system:starter"
        assert row.cost_last_run == pytest.approx(0.001)
        assert row.cost_total == pytest.approx(0.003)
        assert row.run_count == 2
        saved = await (await transcript_store(session)).load(row.transcript_id)
        assert saved.deferred_tool_requests is None
        assert saved.usage.requests == 2
        assert saved.usage.total_tokens == row.estimated_tokens
        assert saved.messages == second.all_messages()
        assert not await pending_approvals(session, [cid])


async def test_closed_chats_never_push_a_review_out_of_the_pending_window(cid):
    owner = f"system:{cid}"
    messages = [
        ModelRequest(parts=[UserPromptPart("Review")]),
        ModelResponse(parts=[ToolCallPart("record", {}, "pending")]),
    ]
    async with AsyncSessionFactory() as session:
        await save_agent_conversation(session, cid, AGENT_NAME, messages, owner)
        try:
            await save_agent_conversation(session, cid + "_next", AGENT_NAME, messages[:1], owner)
            pending = await list_user_conversations(
                owner,
                AGENT_NAME,
                limit=1,
                pending_only=True,
                session=session,
            )
            assert [r["conversation_id"] for r in pending] == [cid]
        finally:
            await delete_conversation(cid + "_next", session=session)


async def test_a_missing_native_transcript_never_replays_a_preview(cid):
    async with AsyncSessionFactory() as session:
        row = await save_agent_conversation(
            session,
            cid,
            AGENT_NAME,
            [ModelRequest(parts=[UserPromptPart("Preview")])],
            "system:starter",
        )
        store = await transcript_store(session)
        await store.delete(row.transcript_id, scope=AGENT_NAME)
        with pytest.raises(RuntimeError, match="missing"):
            await get_conversation_messages(cid, session=session)
        await session.rollback()


async def test_approval_receipts_respect_private_and_redacted_tools():
    from types import SimpleNamespace

    from api.src.agent_conversations.hitl import extract_tool_results

    request = ModelRequest(
        parts=[
            ToolReturnPart("read", "hidden", "private", ui_visibility="private"),
            ToolReturnPart("read", "hidden", "redacted", ui_visibility="redacted"),
            ToolReturnPart("record", "public", "visible"),
        ]
    )
    assert extract_tool_results(SimpleNamespace(new_messages=lambda: [request])) == {
        "visible": "public"
    }
