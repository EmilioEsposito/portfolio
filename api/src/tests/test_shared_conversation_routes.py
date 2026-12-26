"""HTTP compatibility, handler isolation, and approval behavior after extraction."""

import asyncio
import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import delete, update

from api.index import app
from api.src.agent_conversations import routes
from api.src.agent_conversations.models import AgentConversation, save_agent_conversation
from api.src.database.database import AsyncSessionFactory
from api.src.utils import clerk
from api.src.zillow_leads import handle
from api.src.zillow_leads.identity import HANDLER

PREFIXES = ("/api/agent-conversations", "/api/sernia-ai")
OPERATIONS = (
    ("GET", "/conversation/unknown"),
    ("GET", "/conversation/unknown/messages"),
    ("GET", "/conversations/history"),
    ("POST", "/conversations/search"),
    ("GET", "/workflow/pending"),
    ("POST", "/conversation/unknown/approve"),
    ("DELETE", "/conversation/unknown"),
)


def person(email="reviewer@serniacapital.com", verified=True):
    return SimpleNamespace(
        id="system:conversation-route-test",
        first_name="Test",
        last_name="Reviewer",
        email_addresses=[
            SimpleNamespace(
                email_address=email,
                verification=SimpleNamespace(status="verified" if verified else "unverified"),
            )
        ],
    )


def test_shared_router_import_and_openapi_do_not_load_an_agent():
    code = """
import importlib.abc
import socket
import sys

class NoAgents(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.startswith("api.src.sernia_ai") or fullname == "api.src.zillow_leads.agent":
            raise AssertionError(f"Shared router loaded an agent: {fullname}")

sys.meta_path.insert(0, NoAgents())
def no_network(*args, **kwargs):
    raise AssertionError("Import must not make external calls")
socket.socket.connect = no_network
from fastapi import FastAPI
from api.src.agent_conversations.routes import router
app = FastAPI()
app.include_router(router, prefix="/api/agent-conversations")
assert len(app.openapi()["paths"]) == 6
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[3],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest_asyncio.fixture
async def client():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


@pytest.fixture
def authorized(monkeypatch):
    monkeypatch.setattr(clerk, "get_auth_user", AsyncMock(return_value=person()))


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("method,path", OPERATIONS)
@pytest.mark.parametrize(
    "identity",
    [
        None,
        person("outsider@example.test"),
        person(verified=False),
        person("qa+clerk_test@serniacapital.com"),
    ],
)
async def test_every_mount_requires_a_verified_sernia_user(
    client, monkeypatch, prefix, method, path, identity
):
    async def caller(_):
        if identity is None:
            from fastapi import HTTPException

            raise HTTPException(401, "Not signed in")
        return identity

    monkeypatch.setattr(clerk, "get_auth_user", caller)
    response = await client.request(method, prefix + path, json={"decisions": []})
    assert response.status_code == 401


@pytest_asyncio.fixture
async def conversations():
    general, lead = f"shared-general-{uuid4()}", f"shared-lead-{uuid4()}"
    async with AsyncSessionFactory() as session:
        for cid, tool, args, metadata in (
            (general, "record_test_decision", {}, {}),
            (
                lead,
                handle.SEND_REPLY,
                {"body": "Synthetic reply", "team_notes": []},
                {
                    "handler": HANDLER,
                    "reply_route": {
                        "to": "synthetic@convo.zillow.com",
                        "subject": "Synthetic inquiry",
                        "reply_to_message_id": "synthetic-message",
                    },
                },
            ),
        ):
            await save_agent_conversation(
                session,
                cid,
                "sernia",
                [
                    ModelRequest(parts=[UserPromptPart("Synthetic inquiry")]),
                    ModelResponse(parts=[ToolCallPart(tool, args, tool_call_id="pending-test")]),
                ],
                # A teammate must retain access, even though this is another user.
                clerk_user_id="system:another-team-member",
                metadata=metadata,
            )
    yield general, lead
    async with AsyncSessionFactory() as session:
        await session.execute(
            delete(AgentConversation).where(AgentConversation.id.in_([general, lead]))
        )
        await session.commit()


@pytest.mark.asyncio
async def test_old_and_new_urls_read_the_same_shared_history(
    client, authorized, conversations, monkeypatch
):
    for cid in conversations:
        for suffix in (f"/conversation/{cid}", f"/conversation/{cid}/messages"):
            responses = [await client.get(prefix + suffix) for prefix in PREFIXES]
            assert all(response.status_code == 200 for response in responses)
            assert responses[0].json() == responses[1].json()
            assert responses[0].json()["pending"][0]["tool_call_id"] == "pending-test"
    # Exercise the real list queries against this test's rows. CI's optional
    # historical seed is independent data, including malformed legacy tool args.
    owner = f"shared-history-test-{uuid4()}"
    async with AsyncSessionFactory() as session:
        await session.execute(
            update(AgentConversation)
            .where(AgentConversation.id.in_(conversations))
            .values(agent_name=owner)
        )
        await session.commit()
    monkeypatch.setattr(routes, "AGENT_NAME", owner)
    for suffix in ("/workflow/pending", "/conversations/history?limit=200"):
        responses = [await client.get(prefix + suffix) for prefix in PREFIXES]
        assert all(response.status_code == 200 for response in responses)
        assert responses[0].json() == responses[1].json()
        listed = {item["conversation_id"] for item in responses[0].json()["conversations"]}
        assert set(conversations) <= listed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [r'{"body": "Unit \q is ready"}', '{"body": "Your tour is'],
    ids=["invalid escape", "cut off"],
)
@pytest.mark.parametrize(
    "tool,metadata",
    [
        ("record_test_decision", {}),
        (
            "agent_share",
            {"relay_targets": {"pending-test": {"preview": {"relay_delivery": "quiet"}}}},
        ),
        (handle.SEND_REPLY, {"handler": HANDLER, "reply_route": {"to": "synthetic@example.test"}}),
        (handle.ASK_TEAM, {"handler": HANDLER}),
    ],
)
async def test_a_call_with_unreadable_arguments_opens_but_cannot_be_approved(
    client, authorized, monkeypatch, stored, tool, metadata
):
    from api.src.sernia_ai import conversation_handler

    send, resume = AsyncMock(), AsyncMock()
    monkeypatch.setattr(handle, "send_reply", send)
    monkeypatch.setattr(conversation_handler, "resume_general_decision", resume)
    cid = f"shared-unreadable-{uuid4()}"
    pending = [{"tool_call_id": "pending-test", "tool_name": tool, "args": stored}]
    try:
        async with AsyncSessionFactory() as session:
            await save_agent_conversation(
                session,
                cid,
                "sernia",
                [
                    ModelRequest(parts=[UserPromptPart("Synthetic inquiry")]),
                    ModelResponse(parts=[ToolCallPart(tool, stored, tool_call_id="pending-test")]),
                ],
                metadata=metadata,
            )
        for override in (None, {"body": "Edited reply"}):
            decision = {
                "tool_call_id": "pending-test",
                "approved": True,
                "override_args": override,
            }
            response = await client.post(
                f"{PREFIXES[0]}/conversation/{cid}/approve", json={"decisions": [decision]}
            )
            assert response.status_code == 404
        send.assert_not_called()
        resume.assert_not_called()
        # Still waiting after the refusals, with the text as stored.
        for suffix in ("", "/messages"):
            response = await client.get(f"{PREFIXES[0]}/conversation/{cid}{suffix}")
            assert response.status_code == 200
            assert response.json()["pending"] == pending
        # The message has it in PydanticAI's wrapper, which the chat's cards take off.
        assert response.json()["messages"][-1]["parts"][0]["input"] == {"INVALID_JSON": stored}
    finally:
        async with AsyncSessionFactory() as session:
            await session.execute(delete(AgentConversation).where(AgentConversation.id == cid))
            await session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", PREFIXES)
async def test_delete_keeps_the_same_shared_team_behavior(
    client, authorized, conversations, prefix
):
    cid = conversations[0]
    response = await client.delete(f"{prefix}/conversation/{cid}")
    assert response.json() == {"success": True, "conversation_id": cid}
    for base in PREFIXES:
        assert (await client.get(f"{base}/conversation/{cid}")).status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_general_approval_still_resumes_and_records_feedback(
    client, authorized, conversations, monkeypatch, approved
):
    from api.src.sernia_ai import conversation_handler, runs

    calls = []
    agent = Agent(
        FunctionModel(lambda *_: ModelResponse(parts=[TextPart("Decision recorded.")])),
        output_type=str,
    )

    @agent.tool_plain(requires_approval=True)
    def record_test_decision() -> str:
        calls.append("executed")
        return "Recorded"

    monkeypatch.setattr(conversation_handler, "sernia_agent", agent)
    monkeypatch.setattr(
        conversation_handler, "resolve_active_run_kwargs", AsyncMock(return_value={})
    )
    monkeypatch.setattr(runs, "create_logged_task", lambda coro, **kwargs: coro.close())
    cid = conversations[0]
    response = await client.post(
        f"{PREFIXES[1]}/conversation/{cid}/approve",
        json={
            "decisions": [
                {
                    "tool_call_id": "pending-test",
                    "approved": approved,
                    "reason": "Synthetic decision",
                }
            ],
            "user_message": "Synthetic reviewer feedback",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"
    assert response.json()["pending"] == []
    assert calls == (["executed"] if approved else [])
    messages = await client.get(f"{PREFIXES[0]}/conversation/{cid}/messages")
    assert "Synthetic reviewer feedback" in messages.text
    assert "Decision recorded." in messages.text


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_lead_approval_uses_stored_handler_and_route(
    client, authorized, conversations, monkeypatch, approved
):
    from api.src.sernia_ai import conversation_handler

    send = AsyncMock(return_value=handle.Delivery("Synthetic reply sent"))
    general = AsyncMock(side_effect=AssertionError("Lead must not run the general agent"))
    monkeypatch.setattr(handle, "send_reply", send)
    monkeypatch.setattr(conversation_handler, "approve_general_conversation", general)
    cid = conversations[1]
    response = await client.post(
        f"{PREFIXES[0]}/conversation/{cid}/approve",
        json={
            "handler": "sernia",
            "decisions": [
                {
                    "tool_call_id": "pending-test",
                    "approved": approved,
                    "override_args": {"body": "Edited reply", "to": "wrong@example.test"},
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["pending"] == []
    general.assert_not_called()
    if approved:
        assert send.await_count == 1
        assert send.await_args.args[0]["to"] == "synthetic@convo.zillow.com"
        assert send.await_args.args[1] == "Edited reply"
    else:
        send.assert_not_called()


@pytest.mark.asyncio
async def test_concurrent_lead_approvals_across_mounts_send_once(
    client, authorized, conversations, monkeypatch
):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def send(*args, **kwargs):
        calls.append(args)
        entered.set()
        await release.wait()
        return handle.Delivery("Synthetic reply sent")

    monkeypatch.setattr(handle, "send_reply", send)
    second_loaded = asyncio.Event()
    load = routes.get_agent_conversation
    loads = 0

    async def observed_load(*args, **kwargs):
        nonlocal loads
        conversation = await load(*args, **kwargs)
        loads += 1
        if loads == 2:
            second_loaded.set()
        return conversation

    monkeypatch.setattr(routes, "get_agent_conversation", observed_load)
    cid = conversations[1]
    body = {"decisions": [{"tool_call_id": "pending-test", "approved": True}]}
    first = asyncio.create_task(client.post(f"{PREFIXES[0]}/conversation/{cid}/approve", json=body))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        second = asyncio.create_task(
            client.post(f"{PREFIXES[1]}/conversation/{cid}/approve", json=body)
        )
        await asyncio.wait_for(second_loaded.wait(), timeout=5)
    finally:
        release.set()
    responses = await asyncio.wait_for(asyncio.gather(first, second), timeout=10)
    assert sorted(response.status_code for response in responses) == [200, 404]
    assert len(calls) == 1
    stale = await client.post(f"{PREFIXES[0]}/conversation/{cid}/approve", json=body)
    assert stale.status_code == 404
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,status,save_partial",
    [
        (ModelHTTPError(429, model_name="test", body="Synthetic provider detail"), 503, True),
        (RuntimeError("Synthetic internal detail"), 500, True),
        (ValueError("No pending conversation"), 404, False),
    ],
)
async def test_general_approval_failure_keeps_status_and_partial_history(
    client, authorized, conversations, monkeypatch, error, status, save_partial
):
    from api.src.sernia_ai import conversation_handler

    captured = [ModelRequest(parts=[UserPromptPart("Synthetic partial progress")])]

    @contextmanager
    def capture():
        yield captured

    save = AsyncMock()
    monkeypatch.setattr(conversation_handler, "capture_run_messages", capture)
    monkeypatch.setattr(
        conversation_handler, "resolve_active_run_kwargs", AsyncMock(return_value={})
    )
    monkeypatch.setattr(conversation_handler, "resume_with_approvals", AsyncMock(side_effect=error))
    monkeypatch.setattr(conversation_handler, "save_failed_run", save)
    response = await client.post(
        f"{PREFIXES[1]}/conversation/{conversations[0]}/approve",
        json={"decisions": [{"tool_call_id": "pending-test", "approved": False}]},
    )
    assert response.status_code == status
    assert "Synthetic provider detail" not in response.text
    assert "Synthetic internal detail" not in response.text
    if save_partial:
        save.assert_awaited_once()
        assert save.await_args.args == (captured,)
        assert save.await_args.kwargs["llm_error"] == isinstance(error, ModelHTTPError)
    else:
        save.assert_not_called()
    # Nothing is running any more, so the request can be closed at once.
    url = f"{PREFIXES[1]}/conversation/{conversations[0]}"
    assert (await client.get(f"{url}/messages")).json()["decision"]["status"] == "interrupted"
    for approved, expected in ((True, 409), (False, status)):
        response = await client.post(
            f"{url}/approve",
            json={"decisions": [{"tool_call_id": "pending-test", "approved": approved}]},
        )
        assert response.status_code == expected


def test_agent_defaults_to_verified_address_and_never_guesses_a_mailbox():
    from fastapi import HTTPException

    from api.src.agent_conversations.auth import _sernia_email

    user = person("unverified@serniacapital.com", verified=False)
    with pytest.raises(HTTPException) as refused:
        _sernia_email(user)
    assert refused.value.status_code == 403
    user.email_addresses.extend(person().email_addresses)
    assert _sernia_email(user) == "reviewer@serniacapital.com"
    user.email_addresses.clear()
    with pytest.raises(HTTPException):
        _sernia_email(user)


def test_team_and_agent_require_a_staff_account_without_verified_test_aliases():
    from fastapi import HTTPException

    from api.src.agent_conversations.auth import _sernia_email

    user = person("reviewer+ops@serniacapital.com")
    assert clerk._require_verified_domain(user, "@serniacapital.com") is user
    assert _sernia_email(user) == "reviewer+ops@serniacapital.com"

    user.email_addresses.extend(person("qa+CLERK_TEST_123@serniacapital.com").email_addresses)
    with pytest.raises(HTTPException) as refused:
        clerk._require_verified_domain(user, "@serniacapital.com")
    assert refused.value.status_code == 401
    with pytest.raises(HTTPException) as refused:
        _sernia_email(user)
    assert refused.value.status_code == 403


@pytest.mark.asyncio
async def test_general_agent_mcp_web_approval_round_trip(client, authorized, monkeypatch, tmp_path):
    """Chat stream -> persisted batch -> competing web decisions -> one provider write."""
    from fastmcp import FastMCP
    from pydantic_ai.messages import ToolReturnPart
    from pydantic_ai.models.function import DeltaToolCall

    from api.src.sernia_ai import chat_runs, conversation_handler, runs
    from api.src.sernia_ai import routes as chat
    from api.src.sernia_ai.general_agent import sernia_agent
    from api.src.sernia_ai.memory import git_sync
    from api.src.sernia_ai.tools import local_mcp

    cid = f"local-mcp-decision-{uuid4()}"
    prefix = f"{PREFIXES[0]}/conversation/{cid}"
    (tmp_path / "MEMORY.md").write_text("local-test-marker")
    for module in (chat, conversation_handler):
        monkeypatch.setattr(module, "WORKSPACE_PATH", tmp_path)
    monkeypatch.setattr(git_sync, "pull_workspace", AsyncMock())
    monkeypatch.setattr(runs, "create_logged_task", lambda coro, **kwargs: coro.close())
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.ALLOWED)
    dispatched = []
    requests = []
    call = FastMCP.call_tool
    send = httpx.AsyncClient.send

    async def trace(server, name, *args, **kwargs):
        if server.name == "sernia-agent-tool" and kwargs.get("run_middleware", True):
            dispatched.append(name)
        return await call(server, name, *args, **kwargs)

    async def provider(self, request, *args, **kwargs):
        if request.url.host == "test":
            return await send(self, request, *args, **kwargs)
        assert request.url.host == "api.openphone.com"
        assert request.method == "POST" and request.url.path == "/v1/contacts"
        requests.append(json.loads(request.content))
        return httpx.Response(201, json={"data": {"id": "CTsynthetic"}})

    monkeypatch.setattr(FastMCP, "call_tool", trace)
    monkeypatch.setattr(httpx.AsyncClient, "send", provider)
    contact = {"first_name": "Sample", "last_name": "Review", "company": "Sernia Capital LLC"}
    mail = {"to": ["nobody@example.org"], "subject": "Must be denied", "body": "No delivery"}

    async def stream(history, info):
        assert "local-test-marker" in info.instructions
        yield {
            0: DeltaToolCall(
                name="quo_create_contact", json_args=json.dumps(contact), tool_call_id="new-contact"
            ),
            1: DeltaToolCall(
                name="google_send_email", json_args=json.dumps(mail), tool_call_id="no-email"
            ),
        }

    def resume(history, info):
        assert "local-test-marker" in info.instructions
        returns = {
            part.tool_call_id: part
            for message in history
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        }
        assert "CTsynthetic" in returns["new-contact"].content
        assert returns["no-email"].outcome == "denied"
        return ModelResponse(parts=[TextPart("Contact approved, email denied.")])

    model = FunctionModel(function=resume, stream_function=stream)
    for module in (chat_runs, conversation_handler):
        monkeypatch.setattr(
            module, "resolve_active_run_kwargs", AsyncMock(return_value={"model": model})
        )

    try:
        with sernia_agent.override(native_tools=[]):
            chat_result = await client.post(
                f"{PREFIXES[1]}/chat",
                json={
                    "id": cid,
                    "trigger": "submit-message",
                    "request_id": str(uuid4()),
                    "messages": [
                        {
                            "role": "user",
                            "id": str(uuid4()),
                            "parts": [{"type": "text", "text": "Prepare both actions."}],
                        }
                    ],
                },
            )
            assert chat_result.status_code == 200
            first = (await client.get(f"{prefix}/messages")).json()
            assert first["run"]["status"] == "completed"
            assert {item["tool_call_id"] for item in first["pending"]} == {
                "new-contact",
                "no-email",
            }
            assert not requests and dispatched == ["read_resource"]
            yes = {"tool_call_id": "new-contact", "approved": True}
            no = {"tool_call_id": "no-email", "approved": False}
            edit = {**yes, "override_args": {"company": "Another company"}}
            for batch, status in [([yes], 409), ([edit, no], 422)]:
                attempted = await client.post(f"{prefix}/approve", json={"decisions": batch})
                assert attempted.status_code == status
            assert not requests
            decided = {"decisions": [yes, no]}
            responses = await asyncio.gather(
                *(
                    client.post(f"{mount}/conversation/{cid}/approve", json=decided)
                    for mount in PREFIXES
                )
            )
            assert sorted(r.status_code for r in responses) == [200, 409]
            done = next(r.json() for r in responses if r.status_code == 200)
            assert done["output"] == "Contact approved, email denied."
            assert (await client.post(f"{prefix}/approve", json=decided)).status_code == 409
            assert not (await client.get(f"{prefix}/messages")).json()["pending"]
            assert (
                len(requests) == 1 and requests[0]["defaultFields"]["company"] == contact["company"]
            )
            assert dispatched == ["read_resource", "read_resource", "quo_create_contact"]
    finally:
        async with AsyncSessionFactory() as session:
            await session.execute(delete(AgentConversation).where(AgentConversation.id == cid))
            await session.commit()


@pytest.mark.asyncio
async def test_new_search_excludes_historical_turns_but_keeps_old_approvals(
    client, authorized, monkeypatch
):
    """File-writer retirement never revives a capability or strands old decisions."""
    from pydantic_ai.messages import ModelMessagesTypeAdapter

    from api.src.agent_conversations.models import remove_conversation
    from api.src.sernia_ai import conversation_handler

    monkeypatch.setenv("SERNIA_KNOWLEDGE_BACKEND", "postgres")
    resume = AsyncMock(side_effect=AssertionError("Never restart the check on a file denial"))
    monkeypatch.setattr(conversation_handler, "resume_general_decision", resume)
    legacy, current = f"legacy-{uuid4()}", f"current-{uuid4()}"
    needle = f"visible-{uuid4()}"
    messages = [ModelRequest(parts=[UserPromptPart(needle)])]
    old_call = ToolCallPart("workspace_edit_file", {"path": "test.md"}, tool_call_id="old")
    prefix = PREFIXES[1]
    try:
        async with AsyncSessionFactory() as session:
            session.add(
                AgentConversation(
                    id=legacy,
                    agent_name="sernia",
                    clerk_user_id="system:synthetic",
                    metadata_={"trigger_source": "scheduled_check"},
                    messages=ModelMessagesTypeAdapter.dump_python(
                        [*messages, ModelResponse(parts=[old_call])], mode="json"
                    ),
                )
            )
            await save_agent_conversation(session, current, "sernia", messages, "system:synthetic")
        for url in PREFIXES:
            result = await client.post(
                url + "/conversations/search", json={"query": needle.upper()}
            )
            assert result.status_code == 200
            assert [r["conversation_id"] for r in result.json()["conversations"]] == [current]
            assert (
                await client.post(
                    url + "/conversations/search", json={"query": needle, "modality": "sms"}
                )
            ).json()["count"] == 0

        old = f"{prefix}/conversation/{legacy}"
        pending = (await client.get(f"{prefix}/workflow/pending")).json()["conversations"]
        assert legacy in {x["conversation_id"] for x in pending}
        assert (await client.get(old + "/messages")).json()["pending"][0]["tool_call_id"] == "old"
        approve = {"decisions": [{"tool_call_id": "old", "approved": True}]}
        deny = {"decisions": [{"tool_call_id": "old", "approved": False}]}
        assert (await client.post(old + "/approve", json=approve)).status_code == 409
        assert (await client.post(old + "/approve", json=deny)).json()["pending"] == []
        assert (await client.post(old + "/approve", json=deny)).status_code == 409
        resume.assert_not_awaited()
        assert not (await client.get(old + "/messages")).json()["pending"]
        async with AsyncSessionFactory() as session:
            assert (await session.get(AgentConversation, legacy)).transcript_id is None
    finally:
        async with AsyncSessionFactory() as session, session.begin():
            for cid in (legacy, current):
                if row := await session.get(AgentConversation, cid):
                    await remove_conversation(session, row)
