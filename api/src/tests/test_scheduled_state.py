"""Scheduled progress and delivery guarantees with real Postgres and synthetic providers."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic_ai import Agent, ApprovalRequired, DeferredToolRequests, DeferredToolResults
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import delete, select

from api.src.database.database import AsyncSessionFactory
from api.src.google.common import service_account_auth
from api.src.google.gmail import service as gmail_service
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.inbox_policy import InboxPolicy
from api.src.sernia_ai.scheduled_state import (
    Sweep,
    finish_check,
    prepare_check,
    scheduled_check_status,
    scheduled_tools,
)
from api.src.sernia_ai.scheduled_state.delivery import dispatch
from api.src.sernia_ai.scheduled_state.models import ScheduledAttempt, ScheduledScan
from api.src.sernia_ai.tools import (
    clickup_tools,
    google_tools,
    local_mcp,
    quo_tools,
    scheduling_tools,
)

pytestmark = pytest.mark.asyncio

PHONE = "+14125550111"
INBOX = "in:inbox newer_than:36h"
LEADS = "in:anywhere newer_than:36h subject:test"
LIST = clickup_tools.CLICKUP_MAINTENANCE_LIST_ID


@pytest_asyncio.fixture
async def deps(tmp_path):
    cid = f"sweep-{uuid4()}"
    now = datetime.now(UTC)
    yield SerniaDeps(
        db_session=None,
        conversation_id=cid,
        user_identifier="test",
        user_name="Pat",
        user_email="pat@serniacapital.com",
        modality="web_chat",
        workspace_path=tmp_path,
        scheduled_inbox=True,
        scheduled_sweep=Sweep(
            now,
            now - timedelta(days=4),
            now - timedelta(hours=4),
            {
                "task_phone": PHONE,
                "mailbox": "pat@serniacapital.com",
                "queries": [INBOX, LEADS],
                "task_list": LIST,
            },
        ),
    )
    async with AsyncSessionFactory() as session, session.begin():
        for model in (ScheduledAttempt, ScheduledScan):
            await session.execute(delete(model).where(model.conversation_id.startswith(cid)))


def _agent(*batches):
    steps = iter(batches)

    def model(messages, info):
        return ModelResponse(parts=next(steps, [TextPart("done")]))

    return Agent(
        FunctionModel(model),
        deps_type=SerniaDeps,
        toolsets=[
            scheduled_tools,
            scheduling_tools.scheduling_toolset,
            quo_tools.quo_toolset.prefixed("quo"),
            google_tools.google_toolset.prefixed("google"),
        ],
        capabilities=[InboxPolicy()],
        output_type=[str, DeferredToolRequests],
    )


async def _state(deps):
    async with AsyncSessionFactory() as session:
        rows = await session.scalars(
            select(ScheduledAttempt).where(ScheduledAttempt.conversation_id == deps.conversation_id)
        )
        return {r.purpose: r.state for r in rows}


async def _scan(deps):
    async with AsyncSessionFactory() as session:
        return await session.get(ScheduledScan, deps.conversation_id)


@pytest.mark.parametrize("transport", [False, True])
async def test_only_complete_provider_reads_can_advance_the_original_scan(
    deps, monkeypatch, transport
):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.ALLOWED if transport else frozenset())
    ctx = SimpleNamespace(deps=deps)
    sweep = deps.scheduled_sweep
    gmail = MagicMock()
    search = gmail.users.return_value.messages.return_value.list
    monkeypatch.setattr(google_tools, "get_delegated_credentials", lambda **_: object())
    monkeypatch.setattr(google_tools, "get_gmail_service", lambda _: gmail)
    search.return_value.execute.return_value = {"messages": [], "nextPageToken": "more"}
    assert "Partial" in await google_tools.search_emails(ctx, INBOX)
    after = int((sweep.previous - timedelta(minutes=5)).timestamp())
    assert search.call_args.kwargs["q"] == f"in:inbox after:{after}"
    search.return_value.execute.return_value = {"messages": []}
    await google_tools.search_emails(ctx, INBOX, user_email_account="other@example.org")
    await google_tools.search_emails(ctx, INBOX + " from:foo")
    assert not sweep.mail
    for query in (INBOX, LEADS):
        await google_tools.search_emails(ctx, query)
    assert sweep.mail == {INBOX, LEADS}

    request = AsyncMock(
        side_effect=[
            httpx.Response(200, json={"tasks": [], "last_page": False}),
            httpx.Response(200, json={"tasks": [], "last_page": True}),
        ]
    )
    monkeypatch.setattr(clickup_tools, "_clickup_request", request)
    await clickup_tools.get_tasks(ctx, LIST)
    assert not sweep.tasks
    await clickup_tools.get_tasks(ctx, LIST)
    assert sweep.tasks

    reply_at = sweep.started_at - timedelta(minutes=10)
    monkeypatch.setattr(quo_tools, "get_all_contacts", AsyncMock(return_value=[]))
    monkeypatch.setattr(quo_tools, "_history_events", AsyncMock(return_value=[]))

    async def provider(self, request, *args, **kwargs):
        assert request.method == "GET"
        assert request.url.path in {"/v1/conversations", "/v1/messages", "/v1/calls"}
        data = []
        if request.url.path == "/v1/messages":
            data = [
                {
                    "id": "ACdemo",
                    "from": PHONE,
                    "direction": "incoming",
                    "createdAt": reply_at.isoformat(),
                    "text": "The next scan is complete.",
                },
            ]
        return httpx.Response(200, json={"data": data}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", provider)
    await _agent(
        [
            ToolCallPart("quo_list_active_sms_threads", {"updated_after_days": 7}),
            ToolCallPart("quo_get_thread_messages", {"phone_number": PHONE, "inbox": "ai"}),
        ]
    ).run("check", deps=deps)
    assert sweep.threads and sweep.reply_at == reply_at
    assert not sweep.complete
    await finish_check(deps, [])
    assert await _scan(deps) is None

    await _agent([ToolCallPart("scheduled_check_status", {})]).run("load status", deps=deps)
    assert sweep.complete
    await finish_check(deps, [{"tool_call_id": "review"}])
    assert not (await _scan(deps)).completed
    resumed = replace(deps, scheduled_sweep=None)
    await prepare_check(resumed)
    assert resumed.scheduled_sweep.previous != sweep.started_at
    await finish_check(resumed, [])
    saved = await _scan(deps)
    assert saved.completed and saved.started_at == sweep.started_at and saved.reply_at == reply_at


async def test_stale_wrong_or_truncated_history_cannot_certify_a_scan(deps):
    sweep = deps.scheduled_sweep
    msg = {"direction": "incoming", "from": PHONE, "createdAt": sweep.started_at.isoformat()}
    sweep.task_history([msg], truncated=True)
    for change in [
        {"from": "+14125550123"},
        {"direction": "outgoing"},
        {"createdAt": "invalid"},
        {"createdAt": sweep.previous.isoformat()},
        {"createdAt": (sweep.started_at + timedelta(seconds=1)).isoformat()},
    ]:
        sweep.task_history([{**msg, **change}], truncated=False)
    assert not sweep.reply_at
    other = replace(deps, scheduled_inbox=False, scheduled_sweep=None)
    await prepare_check(other)
    assert other.scheduled_sweep is None
    with pytest.raises(PermissionError):
        await scheduled_check_status(SimpleNamespace(deps=other))


@pytest.mark.parametrize("approved", [True, False])
async def test_review_is_once_only_across_real_approval_continuations(deps, monkeypatch, approved):
    external = {"id": "CT-vendor", "defaultFields": {"firstName": "Pat", "company": "Vendor"}}
    monkeypatch.setattr(quo_tools, "find_contact_by_phone", AsyncMock(return_value=external))
    sent = AsyncMock(return_value=httpx.Response(202))
    monkeypatch.setattr(httpx.AsyncClient, "send", sent)
    key = "maintenance-follow-up:" + uuid4().hex
    args = {"message": "Test", "to": PHONE, "scheduled_item_key": key}
    agent = _agent([ToolCallPart("quo_send_sms", args, "review")])
    paused = await agent.run("Send", deps=deps)
    assert [call.tool_call_id for call in paused.output.approvals] == ["review"]
    assert await _state(deps) == {key: "pending"}
    await finish_check(deps, [{"tool_call_id": "review"}])
    other = replace(deps, conversation_id=deps.conversation_id + "-next")
    retry = _agent([ToolCallPart("quo_send_sms", {**args, "message": "Reworded"}, "again")])
    assert (await retry.run("Retry", deps=other)).output == "done"
    sent.assert_not_awaited()
    deps.inbox_sms_internal = {"review": False}

    async def resume():
        return await agent.run(
            deps=deps,
            message_history=paused.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={"review": approved}),
        )

    assert (await resume()).output == "done"
    await finish_check(deps, [])
    assert await _state(deps) == {key: "accepted" if approved else "closed"}
    await resume()
    assert sent.await_count == int(approved)


async def test_email_waits_before_provider_dispatch_and_cannot_be_approved_twice(deps, monkeypatch):
    key = "test-follow-up:" + uuid4().hex
    submit = AsyncMock(return_value={"id": "M-sent"})
    monkeypatch.setattr(google_tools, "get_delegated_credentials", lambda **kw: kw["user_email"])
    monkeypatch.setattr(google_tools, "_send_email", submit)
    args = {
        "to": ["pat@example.org"],
        "subject": "Test",
        "body": "Test",
        "scheduled_item_key": key,
    }
    agent = _agent([ToolCallPart("google_send_email", args, "email")])
    paused = await agent.run("Send", deps=deps)
    assert [call.tool_call_id for call in paused.output.approvals] == ["email"]
    assert await _state(deps) == {key: "pending"}
    assert (
        await _agent([ToolCallPart("google_send_email", args)]).run("Retry", deps=deps)
    ).output == "done"
    submit.assert_not_awaited()
    for _ in range(2):
        await agent.run(
            deps=deps,
            message_history=paused.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={"email": True}),
        )
    assert await _state(deps) == {key: "accepted"}
    submit.assert_awaited_once()


async def test_overlapping_batches_legacy_resumption_and_timeout_preserve_holds(deps):
    first, shared, last = sorted(uuid4().hex for _ in range(3))
    prefix = "maintenance-follow-up:"
    attempts = [
        (
            SimpleNamespace(
                deps=replace(deps, conversation_id=deps.conversation_id + i),
                tool_call_id=i,
                tool_call_approved=False,
            ),
            {"to": PHONE, "scheduled_item_key": prefix + ids},
        )
        for i, ids in [("1", f"{first},{shared}"), ("2", f"{shared},{last}")]
    ]

    async def propose(ctx, args):
        try:
            await dispatch(ctx, "quo_send_sms", args, AsyncMock(side_effect=ApprovalRequired()))
        except ApprovalRequired:
            return True
        return False

    winners = await asyncio.gather(*(propose(*attempt) for attempt in attempts))
    assert sum(winners) == 1
    owner, args = attempts[winners.index(True)]
    loser, _ = attempts[winners.index(False)]
    assert await _state(loser.deps) == {}
    owner.tool_call_approved = True
    send = AsyncMock(side_effect=TimeoutError)
    # A legacy approval has only the exact stored call id and recipients.
    assert "Blocked" in await dispatch(owner, "quo_send_sms", {"to": "+14125550123"}, send)
    with pytest.raises(TimeoutError):
        await dispatch(owner, "quo_send_sms", {"to": PHONE}, send)
    assert "Blocked" in await dispatch(owner, "quo_send_sms", args, send)
    send.assert_awaited_once()
    assert not await propose(loser, args)
    sweep = owner.deps.scheduled_sweep
    sweep.tasks = sweep.threads = sweep.status_read = True
    sweep.mail = {INBOX, LEADS}
    sweep.reply_at = sweep.previous_reply
    await finish_check(owner.deps, [])
    assert await _scan(owner.deps) is None
    assert list((await _state(owner.deps)).values()) == ["uncertain", "uncertain"]


async def test_no_approval_without_key(deps):
    args = {"to": ["pat@example.org"], "subject": "Test", "body": "Test"}
    result = await _agent([ToolCallPart("google_send_email", args)]).run("Send", deps=deps)
    assert result.output == "done"
    assert not await _state(deps)


async def test_delayed_job_claim_survives_scheduler_restart(deps, monkeypatch):
    submit = AsyncMock(return_value={"id": "M-sent"})
    monkeypatch.setattr(service_account_auth, "get_delegated_credentials", lambda **kw: object())
    monkeypatch.setattr(gmail_service, "send_email", submit)
    scheduler = MagicMock()
    monkeypatch.setattr(scheduling_tools, "get_scheduler", lambda: scheduler)
    key = "test-later:" + uuid4().hex
    args = {
        "to": ["pat@example.org"],
        "subject": "Test",
        "body": "Test",
        "send_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
        "scheduled_item_key": key,
    }
    agent = _agent([ToolCallPart("schedule_email", args, "later")])
    paused = await agent.run("Queue", deps=deps)
    assert await _state(deps) == {key: "pending"}
    await agent.run(
        deps=deps,
        message_history=paused.all_messages(),
        deferred_tool_results=DeferredToolResults(approvals={"later": True}),
    )
    assert await _state(deps) == {key: "queued"}
    submit.assert_not_awaited()
    job = scheduler.add_job.call_args.kwargs
    for _ in range(2):
        monkeypatch.setattr(scheduling_tools, "_started", set())
        await job["func"](**job["kwargs"])
    submit.assert_awaited_once()
    assert await _state(deps) == {key: "accepted"}


@pytest.mark.parametrize("transport", [False, True])
@pytest.mark.parametrize("channel", ["sms", "group", "email"])
async def test_automatic_internal_delivery_is_reserved_once(deps, monkeypatch, channel, transport):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.ALLOWED if transport else frozenset())
    key = f"staff-alert:{uuid4().hex}"
    if channel == "email":
        name = "google_send_email"
        args = {
            "to": ["pat@serniacapital.com", "alex@SERNIACAPITAL.COM"],
            "subject": "Work",
            "body": "Update",
        }
        sent = AsyncMock(return_value={"id": "accepted"})
        monkeypatch.setattr(google_tools, "_send_email", sent)
        monkeypatch.setattr(google_tools, "get_delegated_credentials", lambda **_: object())
    else:
        name = "quo_send_sms"
        other = "+14125550112"
        args = {"to": PHONE if channel == "sms" else [PHONE, other], "message": "Update"}

        async def team(phone, client):
            return {
                "id": "CT" + phone[1:],
                "defaultFields": {"firstName": "Team", "company": quo_tools.QUO_INTERNAL_COMPANY},
            }

        monkeypatch.setattr(quo_tools, "find_contact_by_phone", team)
        sent = AsyncMock(return_value=httpx.Response(202))
        monkeypatch.setattr(httpx.AsyncClient, "send", sent)
    args["scheduled_item_key"] = key

    async def deliver(suffix):
        agent = _agent([ToolCallPart(name, args, "send-" + suffix)])
        result = await agent.run(
            "Update", deps=replace(deps, conversation_id=deps.conversation_id + suffix)
        )
        assert result.output == "done"

    await asyncio.gather(deliver("-first"), deliver("-retry"))
    sent.assert_awaited_once()
    assert [
        await _state(replace(deps, conversation_id=deps.conversation_id + suffix))
        for suffix in ("-first", "-retry")
    ].count({key: "accepted"}) == 1


@pytest.mark.parametrize("change", ["none", "role", "contact", "missing"])
async def test_automatic_queued_text_revalidates_at_delivery(deps, monkeypatch, change):
    key = "maintenance-follow-up:" + uuid4().hex
    contact = {
        "id": "CT-one",
        "defaultFields": {"firstName": "Team", "company": quo_tools.QUO_INTERNAL_COMPANY},
    }
    lookup = AsyncMock(return_value=contact)
    sent = AsyncMock(return_value=httpx.Response(202))
    scheduler = MagicMock()
    monkeypatch.setattr(quo_tools, "find_contact_by_phone", lookup)
    monkeypatch.setattr(httpx.AsyncClient, "send", sent)
    monkeypatch.setattr(scheduling_tools, "get_scheduler", lambda: scheduler)
    args = {
        "to": PHONE,
        "message": "Follow up",
        "scheduled_item_key": key,
        "send_at": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
    }
    agent = _agent([ToolCallPart("schedule_sms", args, "queue")])
    assert (await agent.run("Queue", deps=deps)).output == "done"
    assert await _state(deps) == {key: "queued"}
    job = scheduler.add_job.call_args.kwargs
    sent.assert_not_awaited()
    if change == "role":
        contact["defaultFields"]["role"] = "Lead"
    if change == "contact":
        contact["id"] = "CT-reassigned"
    if change == "missing":
        lookup.return_value = None
    if change == "none":
        await job["func"](**job["kwargs"])
        assert await _state(deps) == {key: "accepted"}
    else:
        with pytest.raises(RuntimeError, match="Recheck"):
            await job["func"](**job["kwargs"])
        assert await _state(deps) == {key: "uncertain"}
    monkeypatch.setattr(scheduling_tools, "_started", set())
    await job["func"](**job["kwargs"])
    assert lookup.await_count == 2
    assert sent.await_count == int(change == "none")


async def test_automatic_queued_email_and_immediate_retry_share_the_same_hold(deps, monkeypatch):
    submit = AsyncMock(return_value={"id": "ok"})
    monkeypatch.setattr(service_account_auth, "get_delegated_credentials", lambda **_: object())
    monkeypatch.setattr(gmail_service, "send_email", submit)
    monkeypatch.setattr(google_tools, "_send_email", submit)
    scheduler = MagicMock()
    monkeypatch.setattr(scheduling_tools, "get_scheduler", lambda: scheduler)
    key = "staff-alert:" + uuid4().hex
    args = {
        "to": ["pat@serniacapital.com"],
        "subject": "Work",
        "body": "Update",
        "scheduled_item_key": key,
    }
    later = {**args, "send_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()}
    agent = _agent(
        [ToolCallPart("schedule_email", later, "later")],
        [ToolCallPart("google_send_email", args, "now")],
    )
    assert (await agent.run("Queue", deps=deps)).output == "done"
    assert await _state(deps) == {key: "queued"}
    submit.assert_not_awaited()
    job = scheduler.add_job.call_args.kwargs
    await job["func"](**job["kwargs"])
    submit.assert_awaited_once()
    assert await _state(deps) == {key: "accepted"}
