"""Scheduled runs, provider dispatch and persisted decisions with synthetic inputs."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic_ai import ApprovalRequired, DeferredToolRequests, ModelRetry
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import delete

from api.src.agent_conversations.delivery import AutoApprovedSend
from api.src.agent_conversations.hitl import ApprovalDecision
from api.src.agent_conversations.models import AgentConversation
from api.src.database.database import AsyncSessionFactory
from api.src.google.gmail.models import EmailMessage
from api.src.open_phone.models import OpenPhoneEvent
from api.src.sernia_ai import conversation_handler, runs
from api.src.sernia_ai.approval_claims import claim_conversation_decision
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.general_agent import sernia_agent
from api.src.sernia_ai.inbox_policy import InboxPolicy
from api.src.sernia_ai.memory import git_sync
from api.src.sernia_ai.tools import clickup_tools, google_tools, local_mcp, quo_tools
from api.src.sernia_ai.triggers import background_agent_runner as runner

pytestmark = pytest.mark.asyncio


@pytest.fixture
def deps(tmp_path, monkeypatch):
    monkeypatch.setattr(git_sync, "pull_workspace", AsyncMock())
    monkeypatch.setattr(runner, "WORKSPACE_PATH", tmp_path)
    return SerniaDeps(
        db_session=None,
        conversation_id=f"inbox-{uuid4()}",
        user_identifier="test",
        user_name="Pat",
        user_email="pat@serniacapital.com",
        modality="web_chat",
        workspace_path=tmp_path,
        scheduled_inbox=True,
    )


def script(*batches):
    steps = iter(batches)

    def model(messages, info):
        parts = next(steps, [TextPart("done")])
        return ModelResponse(parts=parts)

    return FunctionModel(model)


async def run(deps, *batches):
    with sernia_agent.override(native_tools=[]):
        return await sernia_agent.run("Review the inbox.", deps=deps, model=script(*batches))


async def test_unknown_tools_require_review_and_malformed_task_routes_are_rejected(deps):
    policy = InboxPolicy()
    ctx = SimpleNamespace(deps=deps, tool_call_approved=False)
    definition = SimpleNamespace(kind="function")
    with pytest.raises(ApprovalRequired):
        await policy.before_tool_execute(
            ctx, call=ToolCallPart("new_mutation", {}), tool_def=definition, args={}
        )
    for approved in (True, False):
        ctx.tool_call_approved = approved
        with pytest.raises(ModelRetry):
            await policy.before_tool_execute(
                ctx,
                call=ToolCallPart("clickup_create_task", {}),
                tool_def=definition,
                args={"list_id": "invalid/list"},
            )


@pytest.mark.parametrize("transport", [False, True])
async def test_scheduled_read_and_new_draft_preserved_but_replacement_waits(
    deps, monkeypatch, transport
):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.ALLOWED if transport else frozenset())
    (deps.workspace_path / "MEMORY.md").write_text("test notes")
    save = AsyncMock(return_value={"id": "r-1", "message": {"id": "m", "threadId": "t"}})
    monkeypatch.setattr(google_tools, "_save_draft", save)
    monkeypatch.setattr(google_tools, "get_delegated_credentials", lambda **_: object())
    draft = {"to": ["tenant@example.org"], "subject": "Review", "body": "Check the window."}
    result = await run(
        deps,
        [
            ToolCallPart("workspace_read_file", {"path": "MEMORY.md"}, "read"),
            ToolCallPart("google_save_email_draft", draft, "new"),
        ],
        [ToolCallPart("google_save_email_draft", {**draft, "draft_id": "r-1"}, "replace")],
    )
    assert [p.tool_call_id for p in result.output.approvals] == ["replace"]
    save.assert_awaited_once()
    deps.scheduled_inbox = False
    # Having the same conversation ID does not restrict a human's next turn.
    assert (
        await run(
            deps,
            [ToolCallPart("workspace_write_file", {"path": "areas/test.md", "content": "human"})],
        )
    ).output == "done"
    assert (deps.workspace_path / "areas/test.md").read_text() == "human"


@pytest.mark.parametrize("transport", [False, True])
async def test_default_review_applies_before_provider_or_workspace_writes(
    deps, monkeypatch, transport
):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.ALLOWED if transport else frozenset())

    async def unexpected(*args, **kwargs):
        pytest.fail("Provider called without approval")

    monkeypatch.setattr(httpx.AsyncClient, "send", unexpected)
    monkeypatch.setattr(google_tools, "get_delegated_credentials", unexpected)
    (deps.workspace_path / "MEMORY.md").write_text("original")
    calls = {
        "workspace_edit_file": {
            "path": "/workspace/MEMORY.md",
            "old_text": "original",
            "new_text": "changed",
        },
        "workspace_write_file": {"path": ".claude/skills/sample/SKILL.md", "content": "changed"},
        "workspace_delete_file": {"path": "MEMORY.md"},
        "clickup_update_task": {"task_id": "123", "status": "closed"},
        "quo_update_task": {"task_id": "TK123", "change": {"completed": True}},
        "quo_create_contact": {"first_name": "Test", "last_name": "Vendor", "company": "Example"},
        "google_send_email": {"to": ["pat@serniacapital.com"], "subject": "Test", "body": "Test"},
        "google_delete_calendar_event_tool": {"event_id": "fake"},
        "emergency_trigger_escalation": {"message": "synthetic"},
        "cancel_scheduled_message": {"job_id": "scheduled_sms_demo"},
        "run_sql": {"query": "SELECT 1"},
    }
    result = await run(deps, [ToolCallPart(name, args, name) for name, args in calls.items()])
    assert isinstance(result.output, DeferredToolRequests)
    assert {p.tool_name for p in result.output.approvals} == set(calls)
    assert (deps.workspace_path / "MEMORY.md").read_text() == "original"
    assert not (deps.workspace_path / ".claude").exists()
    assert not deps.inbox_workspace_changed


@pytest.mark.parametrize("transport", [False, True])
async def test_verified_task_creations_are_reserved_across_checks_and_providers(
    deps, monkeypatch, transport
):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.ALLOWED if transport else frozenset())
    gmail = uuid4().hex[:16]
    activity = f"AC{uuid4().hex}"
    now = datetime.now(UTC)
    async with AsyncSessionFactory() as session, session.begin():
        session.add(
            EmailMessage(
                message_id=gmail,
                thread_id=gmail,
                received_date=now,
                from_address="contact@example.org",
                raw_payload={},
                label_ids=["INBOX"],
            )
        )
        session.add(
            OpenPhoneEvent(
                event_id=activity,
                event_type="message.received",
                event_timestamp=now,
                event_data={"data": {"object": {"id": activity, "direction": "incoming"}}},
            )
        )
    writes = []

    async def clickup(method, path, **kwargs):
        assert (method, path) == ("POST", "/list/123/task")
        assert "source_message_id" not in kwargs["json"]
        writes.append("clickup")
        return httpx.Response(201, json={"id": "task", "name": "Test"})

    async def quo(self, request, *args, **kwargs):
        assert (request.method, request.url.path) == ("POST", "/v1/tasks")
        assert b"sourceMessageId" not in request.content
        writes.append("quo")
        return httpx.Response(201, json={"data": {"id": "TKdemo"}}, request=request)

    monkeypatch.setattr(clickup_tools, "_clickup_request", clickup)
    monkeypatch.setattr(httpx.AsyncClient, "send", quo)

    def actions(first, second):
        return [
            ToolCallPart(
                "clickup_create_task",
                {"list_id": "123", "name": "Repair", "source_message_id": first},
            ),
            ToolCallPart(
                "quo_create_task",
                {"title": "Test", "description": "Test", "source_message_id": second},
            ),
        ]

    try:
        assert (await run(deps, actions(gmail, activity))).output == "done"
        assert sorted(writes) == ["clickup", "quo"]
        deps.conversation_id = f"inbox-{uuid4()}"
        for pair in ((activity, gmail), (None, f"AC{uuid4().hex}")):
            pending = await run(deps, actions(*pair))
            assert len(pending.output.approvals) == 2
        assert len(writes) == 2
    finally:
        async with AsyncSessionFactory() as session, session.begin():
            await session.execute(
                delete(AutoApprovedSend).where(
                    AutoApprovedSend.idempotency_key.in_(
                        [f"scheduled-inbox-task:{x}" for x in (gmail, activity)]
                    )
                )
            )
            await session.execute(delete(OpenPhoneEvent).where(OpenPhoneEvent.event_id == activity))
            await session.execute(delete(EmailMessage).where(EmailMessage.message_id == gmail))


@pytest.mark.parametrize("switch_line", [True, False])
async def test_claimed_approval_preserves_inbox_origin_and_sms_routing(
    deps, monkeypatch, switch_line
):
    tasks = []

    def close(coro, *, name=None):
        tasks.append(name)
        coro.close()

    monkeypatch.setattr(runs, "create_logged_task", close)
    internal = {"defaultFields": {"firstName": "Test", "company": quo_tools.QUO_INTERNAL_COMPANY}}
    monkeypatch.setattr(quo_tools, "find_contact_by_phone", AsyncMock(return_value=internal))
    sent = AsyncMock(return_value=httpx.Response(202))
    monkeypatch.setattr(httpx.AsyncClient, "send", sent)
    monkeypatch.setattr(local_mcp, "ENABLED", {"quo_send_sms"})
    cid = deps.conversation_id
    memory = deps.workspace_path / "MEMORY.md"
    first = [
        ToolCallPart("quo_send_sms", {"message": "Test", "to": "+14125550111"}, "sms"),
        ToolCallPart("workspace_write_file", {"path": "MEMORY.md", "content": "reviewed"}, "save"),
    ]
    next_call = ToolCallPart("workspace_delete_file", {"path": "MEMORY.md"}, "later")
    model = script(first, [next_call])
    for module in (runs, conversation_handler):
        monkeypatch.setattr(
            module, "resolve_active_run_kwargs", AsyncMock(return_value={"model": model})
        )
    try:
        with sernia_agent.override(native_tools=[]):
            outcome = await runner.execute_trigger_run(
                trigger_source="scheduled_check",
                trigger_prompt="Check the inbox.",
                trigger_metadata={"trigger_source": "scheduled_check"},
                conversation_id=cid,
            )
            assert {p["tool_call_id"] for p in outcome.pending} == {"save", "sms"}
            assert not memory.exists() and "git_sync" not in tasks
            sent.assert_not_awaited()
            if switch_line:
                internal["defaultFields"].pop("company")
            async with AsyncSessionFactory() as session:
                claim = await claim_conversation_decision(session, cid, ["save", "sms"], sms=False)
                assert claim.inbox_sms_internal == {"sms": True}
                deps.scheduled_inbox = False
                deps.db_session = session
                result = await conversation_handler.resume_general_decision(
                    deps,
                    [ApprovalDecision("sms", True), ApprovalDecision("save", True)],
                    clerk_user_id="system:inbox-test-reviewer",
                    trigger_source="test-review",
                    claim=claim,
                )
            assert [p["tool_call_id"] for p in result["pending"]] == ["later"]
            assert memory.read_text() == "reviewed" and tasks.count("git_sync") == 1
            assert sent.await_count == (0 if switch_line else 1)
    finally:
        async with AsyncSessionFactory() as session, session.begin():
            await session.execute(delete(AgentConversation).where(AgentConversation.id == cid))
