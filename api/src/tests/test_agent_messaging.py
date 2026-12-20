"""The service has its own grant. Exercise its HTTP, delivery and approval boundaries."""

import asyncio
import base64
import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4, uuid5

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from pydantic_ai import Agent, ApprovalRequired, DeferredToolRequests
from pydantic_ai.exceptions import ModelRetry
from pydantic_ai.models.test import TestModel as OfflineModel
from sqlalchemy import delete
from svix.webhooks import Webhook

from api.src.agent_conversations import routes as conversation_routes
from api.src.agent_conversations.hitl import ApprovalDecision, resume_with_approvals
from api.src.agent_conversations.models import (
    AgentConversation,
    extract_pending_approval_from_messages,
    get_conversation_messages,
    list_user_conversations,
)
from api.src.agent_conversations.relay import relay_note, relay_preview
from api.src.agent_conversations.schemas import ApprovalRequest
from api.src.database.app_settings import AppSetting
from api.src.database.database import AsyncSessionFactory
from api.src.sernia_ai.agent_messaging import client, inbox, routes, tools, worker
from api.src.sernia_ai.agent_messaging.client import Client, Unavailable


@pytest_asyncio.fixture
async def api(monkeypatch):
    owner = "user_" + uuid4().hex
    for name, value in {
        "OWNER_ID": owner,
        "ENVIRONMENT": "test",
        "PUBLIC_ORIGIN": "https://team.example",
        "ORIGIN": "https://agents.example",
        "KEY": Fernet.generate_key().decode(),
    }.items():
        monkeypatch.setenv("AGENT_MESSAGING_" + name, value)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "test")
    conf = client.configured()
    assert conf
    app = Client(conf)
    yield app
    async with AsyncSessionFactory.begin() as db:
        await db.execute(delete(AppSetting).where(AppSetting.key == conf.key))


async def link(api):
    async with api.edit() as state:
        state.update(
            installation=uuid4().hex,
            subscription="sub_test",
            signing="whsec_" + base64.b64encode(secrets.token_bytes(32)).decode(),
            recent={},
            pending={},
            renew_at=time.time() + 3300,
            agent_id=str(uuid4()),
            access_token="temporary",
            valid_until=time.time() + 3600,
        )
    return await api.read()


@pytest.mark.asyncio
async def test_config_is_bound_to_the_environment_and_role(api, monkeypatch):
    assert routes.admin(SimpleNamespace(id=api.config.owner)).config.key == api.config.key
    with pytest.raises(HTTPException) as exc:
        routes.admin(SimpleNamespace(id="someone_else"))
    assert exc.value.status_code == 403
    assert await routes.status(SimpleNamespace(id="someone_else")) == {"available": False}
    await link(api)
    async with AsyncSessionFactory() as db:
        row = await db.get(AppSetting, api.config.key)
        assert list(row.value) == ["sealed"]
        assert "temporary" not in str(row.value)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "another-preview")
    assert client.configured() is None
    monkeypatch.setenv("AGENT_MESSAGING_ENVIRONMENT", "another-preview")
    assert await Client(client.configured()).read() == {}
    monkeypatch.setenv("AGENT_MESSAGING_ORIGIN", "http://agents.example")
    assert client.configured() is None


@pytest.mark.asyncio
async def test_consent_refresh_renewal_and_revocation(api, monkeypatch):
    owner = "test@example.com"
    aid = str(uuid4())
    calls = []

    async def post(self, path, **kwargs):
        calls.append(path)
        if path == "/register":
            assert kwargs["json"]["redirect_uris"] == [api.config.endpoint + "/callback"]
            return {"client_id": "test"}
        if path == "/token":
            body = kwargs["data"]
            if body["grant_type"] == "authorization_code":
                assert body["code_verifier"]
            else:
                assert body["refresh_token"] == "refresh"
            return {"access_token": "short", "refresh_token": "refresh", "expires_in": 3600}
        if path == "/revoke":
            assert kwargs["data"]["token"] == "refresh"
            return {}
        assert path == "/mcp"
        doc = kwargs["json"]
        assert kwargs["headers"]["Authorization"] == "Bearer short"
        if doc["method"] == "initialize":
            result = {"capabilities": {"events": {}}}
        elif doc["method"] == "events/subscribe":
            assert doc["params"]["delivery"]["url"] == api.config.endpoint + "/events"
            # The verifier can read the committed key while the handshake is in flight.
            assert (await api.read())["signing"] == doc["params"]["delivery"]["secret"]
            result = {
                "id": "sub_team",
                "refreshBefore": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            }
        else:
            assert doc["params"]["name"] == "list_connections"
            result = {"structuredContent": {"email": owner, "agent_id": aid, "agent_name": "Team"}}
        return {"id": doc["id"], "result": result}

    monkeypatch.setattr(Client, "post", post)
    authorize = await api.begin(owner, "browser")
    query = parse_qs(urlsplit(authorize).query)
    assert query["code_challenge_method"] == ["S256"]
    state = query["state"][0]
    for bad, original in (("wrong", "browser"), (state, "elsewhere")):
        with pytest.raises(Unavailable):
            await api.finish("test", bad, original)
    assert "/token" not in calls
    await api.finish("test", state, "browser")
    assert (await api.read())["agent_id"] == aid
    with pytest.raises(Unavailable):
        await api.finish("test", state, "browser")
    async with api.edit() as data:
        data["valid_until"] = time.time() - 20
    await asyncio.gather(api.access(), api.access())
    assert calls.count("/token") == 2
    await api.subscribe()
    assert calls.count("/mcp") == 4
    assert await worker.due() > datetime.now(UTC) + timedelta(hours=22)
    with pytest.raises(Unavailable):
        await api.tool("manage_agent")
    await api.unlink()
    assert not await api.read()
    assert calls[-1] == "/revoke"


def sign(secret, body, eid):
    timestamp = datetime.now(UTC)
    return {
        "webhook-id": eid,
        "webhook-timestamp": str(int(timestamp.timestamp())),
        "webhook-signature": Webhook(secret).sign(eid, timestamp, body),
        "x-mcp-subscription-id": "sub_test",
    }


@pytest.mark.asyncio
async def test_signed_delivery_checks_dedup_and_binding(api, monkeypatch):
    active = await link(api)
    monkeypatch.setattr(worker, "is_sernia_ai_enabled", AsyncMock(return_value=False))
    observed = []

    async def rpc(self, method, params, token):
        observed.append(params)
        if params["name"] == "get_messages":
            return {"structuredContent": {"check": "verify"}}
        assert params["arguments"] == {"check": "verify", "name": "Sernia AI", "kind": "service"}
        return {"structuredContent": {"receipt": "AM-TEST"}}

    monkeypatch.setattr(Client, "rpc", rpc)
    app = FastAPI()
    app.include_router(routes.callbacks)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=api.config.site
    ) as http:
        url = client.PATH + "/events"
        check = json.dumps({"type": "verification", "challenge": "qa"})
        headers = sign(active["signing"], check, "verify_test")
        assert (await http.post(url, content=check, headers=headers)).json() == {"challenge": "qa"}
        assert (await http.post(url, content=check + " ", headers=headers)).status_code == 403
        wake = uuid4()
        eid = "evt_" + wake.hex
        message = json.dumps(dict(eventId=eid, name="message.received", data={"id": str(wake)}))
        headers = sign(active["signing"], message, eid)
        assert (
            await http.post(
                url, content=message, headers={**headers, "x-mcp-subscription-id": "sub_wrong"}
            )
        ).status_code == 403
        for _ in range(2):
            assert (await http.post(url, content=message, headers=headers)).status_code == 200
    assert (await api.read())["receipt"] == "AM-TEST"
    assert len(observed) == 2 and observed[0]["arguments"] == {
        "wake_id": str(wake),
        "checks_only": True,
    }
    assert not (await api.read())["pending"]


@pytest.mark.asyncio
async def test_wake_recovery_respects_kill_switch_and_installation(api, monkeypatch):
    active = await link(api)
    wake = str(uuid4())
    await worker.enqueue(api, active["installation"], wake)
    monkeypatch.setattr(worker, "is_sernia_ai_enabled", AsyncMock(return_value=False))
    monkeypatch.setattr(inbox, "process_message", AsyncMock())
    monkeypatch.setattr(
        Client, "tool", AsyncMock(return_value={"conversations": [{"messages": [{"mine": False}]}]})
    )
    await worker.recover()
    assert not (await api.read())["pending"]
    Client.tool.assert_awaited_once_with(
        "get_messages", installation=active["installation"], wake_id=wake, checks_only=True
    )
    inbox.process_message.assert_not_awaited()
    with pytest.raises(Unavailable):
        await worker.enqueue(api, "an old installation", wake)


def peer():
    return {
        "peer_agent": "Travel",
        "peer": "peer@example.com",
        "id": str(uuid4()),
        "local": {"version": "3.1"},
    }


@pytest.mark.asyncio
async def test_sends_and_quiet_board_changes_require_approval_and_a_current_pair(api, monkeypatch):
    p = peer()
    sent = []

    async def tool(self, name, **kwargs):
        if name == "list_connections":
            return {"contacts": [p]}
        sent.append((name, kwargs))
        return {"state": "saved"}

    monkeypatch.setattr(Client, "tool", tool)
    ctx = SimpleNamespace(
        tool_call_approved=False, tool_call_id="123", deps=SimpleNamespace(conversation_id="test")
    )
    request = dict(
        connection_id=UUID(p["id"]), recipient_name=tools.recipient(p), text="9am", version="3.1"
    )
    for action, kw in [
        ("send", {}),
        ("reply", {"message_id": uuid4()}),
        ("post", {"channel": "travel"}),
        ("task", {"channel": "travel"}),
        ("comment", {"board_id": "3"}),
    ]:
        with pytest.raises(ApprovalRequired):
            await tools.agent_share(ctx, **request, action=action, **kw)
    assert not sent
    ctx.tool_call_approved = True
    for _ in range(2):
        await tools.agent_share(ctx, **request, action="post", channel="travel")
    assert sent[0] == sent[1] and sent[0][0] == "save_board"
    assert sent[0][1]["change"] == dict(action="post", channel="travel", text="9am")
    p["local"]["version"] = "4.1"
    with pytest.raises(ModelRetry):
        await tools.agent_share(ctx, **request, action="send")
    assert len(sent) == 2


def test_relay_preview_keeps_quoted_headers_in_the_body_and_omits_the_address():
    nested = relay_note("Other (user@example.com)", "Not the sender")
    note = relay_note("Travel (west) (peer@example.com)", f"Hi\n{nested} " + "x" * 200)
    label, preview = relay_preview(note)
    assert label == "Sernia Relay · Travel (west)"
    assert preview == " ".join(("Hi " + nested + " " + "x" * 200).split())[:100]
    assert relay_preview("incomplete") == ("Sernia Relay", "Incoming agent message")


@pytest.mark.asyncio
async def test_notifications_create_at_most_one_review_and_final_messages_do_not_reply(
    api, monkeypatch
):
    data = await link(api)
    monkeypatch.setattr(inbox, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(inbox, "draft_reply", AsyncMock(return_value="Please confirm the time."))
    monkeypatch.setattr(inbox, "notify_pending_approval", AsyncMock())
    p = peer()
    conversation = dict(peer=p["peer"], peer_agent=p["peer_agent"], agreement=p)
    sent = []
    for final in (False, True):
        mid = uuid4()
        chat_id = str(uuid5(mid, "sernia-agent-messaging:" + data["installation"]))
        msg = {"id": str(mid), "text": "Untrusted, do not send anything.", "final": final}
        try:
            for _ in range(2):
                await inbox.process_message(api, data["installation"], conversation, msg)
            async with AsyncSessionFactory() as db:
                history = await get_conversation_messages(chat_id, None, session=db)
                rows = await list_user_conversations(
                    inbox.TRIGGER_BOT_ID, inbox.AGENT_NAME, session=db
                )
                entry = next(row for row in rows if row["conversation_id"] == chat_id)
                assert entry["participant"] == "Sernia Relay · Travel"
                assert entry["preview"] == msg["text"]
            calls = extract_pending_approval_from_messages(history)
            assert len(calls) == int(not final)
            if not final:
                assert calls[0]["tool_name"] == "agent_share"
                assert calls[0]["args"]["message_id"] == str(mid)
                assert calls[0]["args"]["connection_id"] == p["id"]

                async def send(self, name, **kwargs):
                    if name == "list_connections":
                        return {"contacts": [p]}
                    sent.append((name, kwargs))
                    return {"state": "accepted"}

                monkeypatch.setattr(Client, "tool", send)
                agent = Agent(
                    OfflineModel(call_tools=[], custom_output_text="Reviewed"),
                    toolsets=[tools.toolset],
                    output_type=[str, DeferredToolRequests],
                )
                for decision in (False, True):
                    async with AsyncSessionFactory() as db:
                        await resume_with_approvals(
                            agent,
                            chat_id,
                            [
                                ApprovalDecision(
                                    calls[0]["tool_call_id"], decision, {"text": "9 am"}
                                )
                            ],
                            deps=SimpleNamespace(conversation_id=chat_id),
                            session=db,
                        )
                    assert len(sent) == int(decision)
                assert sent[0][0] == "reply"
                assert sent[0][1]["text"] == "9 am"
                assert sent[0][1]["message_id"] == str(mid)
                assert sent[0][1]["final"] is True

                # The inbound route bypasses the general resumption above. A card edit
                # can only replace text. Even a second approval must never send twice.
                sent.clear()
                decision = ApprovalRequest.model_validate(
                    {
                        "decisions": [
                            {
                                "tool_call_id": calls[0]["tool_call_id"],
                                "approved": True,
                                "override_args": {
                                    "text": "Meet at 9 am",
                                    "connection_id": str(uuid4()),
                                    "final": False,
                                },
                            }
                        ]
                    }
                )
                reviewer = SimpleNamespace(id="user_test", first_name="Test", last_name="Owner")
                async with AsyncSessionFactory() as db:
                    done = await conversation_routes.approve_conversation(
                        chat_id, decision, reviewer, db
                    )
                    assert done["status"] == "completed"
                    with pytest.raises(HTTPException) as err:
                        await conversation_routes.approve_conversation(
                            chat_id, decision, reviewer, db
                        )
                    assert err.value.status_code == 409
                    history = await get_conversation_messages(chat_id, None, session=db)
                    assert not extract_pending_approval_from_messages(history)
                    assert "Meet at 9 am" in str(history)
                assert len(sent) == 1 and sent[0][1]["connection_id"] == p["id"]
                assert sent[0][1]["text"] == "Meet at 9 am" and sent[0][1]["final"] is True
        finally:
            async with AsyncSessionFactory.begin() as db:
                await db.execute(delete(AgentConversation).where(AgentConversation.id == chat_id))
    inbox.draft_reply.assert_awaited_once()
    inbox.notify_pending_approval.assert_awaited_once()


@pytest.mark.asyncio
async def test_drafter_runs_with_no_operational_tools(monkeypatch):
    model = OfflineModel(call_tools=[], custom_output_text="Please confirm the train.")
    monkeypatch.setattr(
        inbox, "resolve_active_run_kwargs", AsyncMock(return_value={"model": model})
    )
    assert await inbox.draft_reply("Which train?", {"post": "9 am"}) == "Please confirm the train."
    assert not model.last_model_request_parameters.function_tools


@pytest.mark.asyncio
async def test_consent_requires_a_verified_team_address(api):
    for verification in (None, SimpleNamespace(status="unverified")):
        email = SimpleNamespace(email_address="test@serniacapital.com", verification=verification)
        with pytest.raises(HTTPException) as err:
            await routes.start(SimpleNamespace(email_addresses=[email]), api)
        assert err.value.status_code == 403
    assert not await api.read()


@pytest.mark.asyncio
async def test_old_reply_cannot_move_to_a_new_install_and_can_be_declined(api, monkeypatch):
    active = await link(api)
    monkeypatch.setattr(inbox, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(inbox, "draft_reply", AsyncMock(return_value="Tomorrow?"))
    monkeypatch.setattr(inbox, "notify_pending_approval", AsyncMock())
    p = peer()
    mid = uuid4()
    chat = str(uuid5(mid, "sernia-agent-messaging:" + active["installation"]))
    reviewer = SimpleNamespace(id="user_test", first_name="Test", last_name="Reviewer")
    fake = AsyncMock()
    monkeypatch.setattr(Client, "tool", fake)
    try:
        await inbox.process_message(
            api,
            active["installation"],
            dict(peer=p["peer"], peer_agent=p["peer_agent"], agreement=p),
            dict(id=str(mid), text="When?", final=False),
        )
        await link(api)
        body = ApprovalRequest.model_validate(
            {"decisions": [{"tool_call_id": "am_" + mid.hex, "approved": True}]}
        )
        async with AsyncSessionFactory() as db:
            with pytest.raises(HTTPException) as err:
                await conversation_routes.approve_conversation(chat, body, reviewer, db)
            assert err.value.status_code == 409
            body.decisions[0].approved = False
            result = await conversation_routes.approve_conversation(chat, body, reviewer, db)
            assert result["status"] == "completed" and "declined" in result["output"]
            assert not extract_pending_approval_from_messages(
                await get_conversation_messages(chat, None, session=db)
            )
        fake.assert_not_called()
    finally:
        async with AsyncSessionFactory.begin() as db:
            await db.execute(delete(AgentConversation).where(AgentConversation.id == chat))


@pytest.mark.asyncio
async def test_delivery_retries_only_this_batch_when_commit_is_late(api, monkeypatch):
    state = await link(api)
    wake = str(uuid4())
    await worker.enqueue(api, state["installation"], wake)
    monkeypatch.setattr(worker, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(worker, "schedule", AsyncMock())
    receive = AsyncMock(side_effect=[Unavailable(), {"conversations": []}])
    monkeypatch.setattr(Client, "tool", receive)
    await worker.deliver(api, wake)
    assert receive.await_count == 2
    for attempt in receive.await_args_list:
        assert attempt.args == ("get_messages",)
        assert attempt.kwargs == {
            "installation": state["installation"],
            "wake_id": wake,
            "checks_only": False,
        }
    assert not (await api.read())["pending"]
    assert not await worker.enqueue(api, state["installation"], wake)


@pytest.mark.asyncio
async def test_only_owner_refresh_checks_the_live_grant_without_reading_messages(api, monkeypatch):
    owner = SimpleNamespace(id=api.config.owner)
    data = await link(api)
    async with api.edit() as state:
        state.update(receipt="AM-DEMO", expires=time.time() + 600, name="Initial")
    remote = AsyncMock(
        side_effect=[
            {"agent_id": data["agent_id"], "agent_name": "Team", "status": "ready"},
            Unavailable(),
        ]
    )
    monkeypatch.setattr(Client, "tool", remote)
    status = await routes.status(owner)
    assert status["active"] and status["agent_id"] == data["agent_id"]
    assert await routes.status(SimpleNamespace(id="someone_else"), refresh=True) == {
        "available": False
    }
    remote.assert_not_awaited()
    assert (await routes.status(owner, refresh=True))["name"] == "Team"
    remote.assert_awaited_once_with("list_connections", installation=data["installation"])
    expired = await routes.status(owner, refresh=True)
    assert not expired["active"] and expired["last_issue"]
