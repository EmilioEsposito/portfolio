"""Scheduled checks through PostgreSQL reservations, real MIME and mock Quo HTTP."""

import asyncio
import base64
import json
from datetime import UTC, date, datetime, timedelta
from email import message_from_bytes, policy
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from sernia_mcp.clients import quo
from sernia_mcp.core import message_templates as templates
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.src.agent_conversations.delivery import AutoApprovedSend
from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import AgentConversation, save_agent_conversation
from api.src.apscheduler_service import service
from api.src.database.database import (
    DATABASE_URL,
    AsyncSessionFactory,
    async_connect_args,
    engine,
)
from api.src.google.gmail import service as gmail
from api.src.sernia_ai.config import QUO_INTERNAL_COMPANY
from api.src.sernia_ai.messaging import lease_reminders as mod
from api.src.sernia_ai.runs import RunOutcome
from api.src.sernia_ai.triggers import background_agent_runner as runner
from api.src.sernia_ai.triggers.scheduled_triggers import run_scheduled_checks

TEAM = "+14125550100"
ONE = "+14125550101"
TWO = "+14125550102"
THREE = "+14125550103"


class Clock(datetime):
    instant = datetime.now(UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz)


def tenant(unit, phone, end, *, role="Tenant", start=None, name="Resident"):
    return {
        "id": f"CT_{uuid4().hex}",
        "defaultFields": {"firstName": name, "role": role, "phoneNumbers": [{"value": phone}]},
        "customFields": [
            {"name": "Property", "value": "555"},
            {"name": "Unit #", "value": unit},
            {"name": "Lease Start Date", "value": str(start or end - timedelta(days=365))},
            {"name": "Lease End Date", "value": f"{end}T16:00:00.000+0000"},
        ],
    }


class Providers:
    def __init__(self):
        self.run_ids = set()
        self.unit = uuid4().hex[:8]
        # The frozen clock lets us pass midnight without patching the ledger.
        self.end = date.today() + timedelta(days=14)
        self.team = {
            "id": mod.QUO_SHARED_TEAM_CONTACT_ID,
            "defaultFields": {"company": QUO_INTERNAL_COMPANY, "phoneNumbers": [{"value": TEAM}]},
        }
        self.contacts = []
        self.detail = {}
        self.posts = []
        self.history = {}
        self.fail = set()
        self.requests = []
        self.gmail = MagicMock()
        self.mail = self.gmail.users.return_value.messages.return_value.send
        self.mail.return_value.execute.return_value = {"id": "fake-gmail"}
        self.inbox = AsyncMock(return_value=RunOutcome(persisted=True))

    def http(self, req):
        self.requests.append(req)
        path = req.url.path
        if path == "/v1/contacts":
            if "pageToken" in req.url.params:
                if "roster" in self.fail:
                    return httpx.Response(503)
                return httpx.Response(200, json={"data": self.contacts[1:]})
            return httpx.Response(
                200, json={"data": [self.team, *self.contacts[:1]], "nextPageToken": "page2"}
            )
        if path.startswith("/v1/contacts/"):
            cid = path.split("/")[-1]
            contact = self.detail.get(cid) or next(x for x in self.contacts if x["id"] == cid)
            return httpx.Response(200, json={"data": contact})
        assert path == "/v1/messages"
        if req.method == "GET":
            assert req.url.params["phoneNumberId"] == mod.QUO_SHARED_EXTERNAL_PHONE_ID
            phone = req.url.params["participants"]
            if "history" in self.fail:
                return httpx.Response(503)
            page = req.url.params.get("pageToken")
            return httpx.Response(200, json=self.history.get((phone, page), {"data": []}))
        body = json.loads(req.content)
        self.posts.append(body)
        if body["to"][0] in self.fail:
            raise httpx.ReadTimeout("uncertain acceptance")
        return httpx.Response(202, json={"data": {"id": "fake-sms"}})

    def decoded_email(self):
        wire = self.mail.call_args.kwargs["body"]["raw"]
        return message_from_bytes(base64.urlsafe_b64decode(wire), policy=policy.default)

    def day(self, days_left):
        Clock.instant = datetime.combine(
            self.end - timedelta(days=days_left), datetime.min.time(), mod.ET
        ) + timedelta(hours=9)

    async def check(self):
        runner._trigger_cooldowns.clear()
        quo.invalidate_contact_cache()
        await run_scheduled_checks()
        for call in self.inbox.await_args_list:
            self.run_ids.add(call.kwargs["conversation_id"])


@pytest_asyncio.fixture
async def env(monkeypatch):
    e = Providers()
    e.day(14)
    monkeypatch.setenv("SERNIA_TEAM_PHONE", TEAM)
    monkeypatch.setattr(mod, "datetime", Clock)
    monkeypatch.setattr(templates, "datetime", Clock)
    monkeypatch.setattr(quo, "_contact_cache", [])
    monkeypatch.setattr(quo, "_cache_ts", float("-inf"))
    monkeypatch.setattr(
        mod,
        "_build_quo_client",
        lambda: httpx.AsyncClient(
            base_url="https://mock.invalid", transport=httpx.MockTransport(e.http)
        ),
    )
    monkeypatch.setattr(
        mod,
        "get_delegated_credentials",
        MagicMock(return_value=MagicMock(scopes=["https://mail.google.com"])),
    )
    monkeypatch.setattr(gmail, "get_gmail_service", lambda creds: e.gmail)
    monkeypatch.setattr(runner, "_trigger_cooldowns", {})
    monkeypatch.setattr(runner, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "execute_trigger_run", e.inbox)
    yield e
    async with AsyncSessionFactory() as db:
        await db.execute(
            delete(AutoApprovedSend).where(AutoApprovedSend.conversation_id.in_(e.run_ids))
        )
        await db.execute(delete(AgentConversation).where(AgentConversation.id.in_(e.run_ids)))
        await db.commit()


@pytest.mark.asyncio
async def test_full_schedule_to_provider_payloads(env):
    a = tenant(env.unit, ONE, env.end, name="A <script>")
    b = tenant(env.unit, TWO, env.end, name="Roommate")
    env.contacts = [a, b]
    env.day(51)
    await env.check()
    assert env.posts == [] and not env.mail.called
    env.day(50)
    await env.check()
    assert len(env.posts) == env.mail.call_count == 1
    sms = env.posts[0]
    assert sms["to"] == [TEAM] and sms["from"] == mod.QUO_SERNIA_AI_PHONE_ID
    assert sms["content"].count(env.unit) == 1 and "(2 contacts)" in sms["content"]
    msg = env.decoded_email()
    assert msg["to"] == "all@serniacapital.com" and msg["from"] == mod.GOOGLE_DELEGATION_EMAIL
    assert not msg["cc"] and not msg["bcc"]
    plain = msg.get_body(("plain",)).get_content()
    html = msg.get_body(("html",)).get_content()
    for body in (sms["content"], plain, html):
        for value in [env.unit, str(env.end), "Buildium", "Quo", "21 days"]:
            assert value in body
    for body in (plain, html):
        assert "Roommate" in body and mod.SHEET in body and "raw_buildium_export" in body
    assert "&lt;script&gt;" in html and "<script>" not in html

    # A restart, another run and crossing into the resident window at ET midnight.
    env.day(22)
    Clock.instant = Clock.instant.replace(hour=23, minute=59).astimezone(UTC)
    await env.check()
    assert len(env.posts) == 1
    Clock.instant += timedelta(minutes=1)
    await env.check()
    assert env.posts[1:] == [
        {
            "from": mod.QUO_SHARED_EXTERNAL_PHONE_ID,
            "to": [phone],
            "content": templates.list_templates()[0].body,
        }
        for phone in (ONE, TWO)
    ]
    assert "within 3 weeks" in env.posts[1]["content"]
    assert "discard" not in env.posts[1]["content"].lower()
    assert "Roommate" not in env.posts[2]["content"]
    assert "Never send or request" in env.inbox.await_args.kwargs["trigger_prompt"]
    a["defaultFields"]["phoneNumbers"][0]["value"] = THREE
    env.day(0)
    await env.check()
    assert len(env.posts) == 3 and env.mail.call_count == 1
    async with AsyncSessionFactory() as db:
        records = (
            await db.scalars(
                select(AutoApprovedSend).where(AutoApprovedSend.conversation_id.in_(env.run_ids))
            )
        ).all()
        assert len(records) == 6  # Each resident has a contact and a phone claim.


@pytest.mark.asyncio
async def test_catch_up_missed_days_and_changed_dates(env):
    a = tenant(env.unit, ONE, env.end)
    b = tenant(env.unit, TWO, env.end + timedelta(days=2))
    env.contacts = [a, b]
    env.day(43)
    await env.check()
    assert env.posts[0]["content"].count(env.unit) == 2
    assert str(env.end) in env.posts[0]["content"]
    # A renewal pushes one out. A new unit appears inside both windows.
    a["customFields"][-1]["value"] = str(env.end + timedelta(days=365))
    env.contacts.append(tenant("new" + env.unit, THREE, env.end))
    env.day(18)
    await env.check()
    assert env.mail.call_count == 2
    assert env.posts[1]["to"] == [TEAM] and "new" + env.unit in env.posts[1]["content"]
    assert [p["to"] for p in env.posts[2:]] == [[TWO], [THREE]]


@pytest.mark.asyncio
async def test_ineligible_and_stale_roster(env):
    a = tenant(env.unit, ONE, env.end)
    invalid = tenant(env.unit, TWO, env.end)
    invalid["customFields"].append(invalid["customFields"][-1])
    env.contacts = [
        invalid,
        tenant("future", TWO, env.end, start=env.end),
        tenant("prior", TWO, env.end, role="Prior Tenant"),
        tenant("lead", TWO, env.end, role="Lead"),
        tenant("expired", TWO, env.end - timedelta(days=15)),
    ]
    await env.check()
    assert not env.posts and not env.mail.called
    env.contacts.append(a)
    env.detail[a["id"]] = {**tenant(env.unit, ONE, env.end + timedelta(days=365)), "id": a["id"]}
    await env.check()
    assert [p["to"] for p in env.posts] == [[TEAM]]
    env.detail.clear()
    a["defaultFields"]["phoneNumbers"].append({"value": TWO})
    await env.check()
    assert len(env.posts) == 1


@pytest.mark.asyncio
async def test_overlap_unknown_delivery_and_duplicate_contact(env):
    env.contacts = [
        tenant(env.unit, ONE, env.end),
        tenant(env.unit, ONE, env.end),
        tenant(env.unit, TWO, env.end),
    ]
    env.fail = {ONE, TEAM}
    runs = [str(uuid4()) for _ in range(2)]
    env.run_ids.update(runs)
    await asyncio.gather(*(mod.run_lease_reminders(cid) for cid in runs))
    env.fail.clear()
    await env.check()
    assert sorted(p["to"][0] for p in env.posts) == [TEAM, ONE, TWO]
    assert env.mail.call_count == 1


@pytest.mark.asyncio
async def test_old_approvals_and_paged_history(env):
    cid = str(uuid4())
    env.run_ids.add(cid)
    env.contacts = [
        tenant(env.unit, ONE, env.end),
        tenant(env.unit, TWO, env.end),
        tenant(env.unit, THREE, env.end),
    ]
    args = {"to": ONE, "message": "Set up USPS mail forwarding at https://moversguide.usps.com/"}
    waiting = ModelResponse(
        parts=[ToolCallPart("quo_send_sms", json.dumps(args), tool_call_id="old")]
    )
    async with AsyncSessionFactory() as db:
        await save_agent_conversation(
            db, cid, AGENT_NAME, [waiting], metadata={"trigger_source": "scheduled_check"}
        )
        await db.commit()
    env.history[(TWO, None)] = {"data": [], "nextPageToken": "second"}
    env.history[(TWO, "second")] = {"data": [{"direction": "outgoing", "text": args["message"]}]}
    env.history[(THREE, None)] = {"data": [{"direction": "incoming", "text": args["message"]}]}
    await env.check()
    assert [p["to"] for p in env.posts] == [[TEAM], [THREE]]
    async with AsyncSessionFactory() as db:
        decided = ModelRequest(parts=[ToolReturnPart("quo_send_sms", "denied", tool_call_id="old")])
        await save_agent_conversation(
            db, cid, AGENT_NAME, [waiting, decided], metadata={"trigger_source": "scheduled_check"}
        )
        await db.commit()
    await env.check()
    assert env.posts[-1]["to"] == [ONE]


@pytest_asyncio.fixture
async def slow_histories(env, monkeypatch):
    """Each read of a stored history takes 50 ms, and a command may take 1.5 seconds."""
    schema = f"slow_{uuid4().hex}"
    slow = create_async_engine(
        DATABASE_URL,
        connect_args={
            **async_connect_args,
            "server_settings": {"search_path": f"{schema},public"},
            "command_timeout": 1.5,
        },
    )
    columns = ", ".join(
        f"{schema}.read(messages) AS messages" if c.name == "messages" else c.name
        for c in AgentConversation.__table__.columns
    )
    async with engine.begin() as db:
        for ddl in (
            f"CREATE SCHEMA {schema}",
            f"CREATE FUNCTION {schema}.read(history json) RETURNS json LANGUAGE plpgsql STABLE "
            "AS $$ BEGIN PERFORM pg_sleep(0.05); RETURN history; END $$",
            f"CREATE VIEW {schema}.agent_conversations AS SELECT {columns} "
            f"FROM public.agent_conversations WHERE id LIKE '{schema}%'",
        ):
            await db.exec_driver_sql(ddl)
    monkeypatch.setattr(mod, "AsyncSessionFactory", async_sessionmaker(slow))
    yield schema
    await slow.dispose()
    async with engine.begin() as db:
        await db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")


@pytest.mark.asyncio
async def test_many_long_histories_do_not_stop_resident_texts(env, slow_histories):
    env.contacts = [tenant(env.unit, ONE, env.end), tenant(env.unit, TWO, env.end)]
    args = {"to": ONE, "message": "Set up USPS mail forwarding at https://moversguide.usps.com/"}
    call = ToolCallPart("quo_send_sms", json.dumps(args), tool_call_id="old")
    ids = [f"{slow_histories}-{i:02d}" for i in range(45)]
    env.run_ids.update(ids)
    async with AsyncSessionFactory() as db:
        for cid in ids:
            parts = [call] if cid == ids[-1] else [TextPart("Nothing to do")]
            db.add(
                AgentConversation(
                    id=cid,
                    agent_name=AGENT_NAME,
                    messages=ModelMessagesTypeAdapter.dump_python(
                        [ModelResponse(parts=parts)], mode="json"
                    ),
                    metadata_={"trigger_source": "scheduled_check"},
                )
            )
        await db.commit()
    await env.check()
    # The approval in the last batch still blocks its own resident.
    assert [p["to"] for p in env.posts] == [[TEAM], [TWO]]


@pytest.mark.asyncio
async def test_errors_are_isolated_and_history_fails_closed(env):
    env.contacts = [tenant(env.unit, ONE, env.end)]
    env.fail = {"roster"}
    await env.check()
    assert env.inbox.await_count == 1 and not env.posts and not env.mail.called
    env.fail = {"history"}
    env.team["defaultFields"]["company"] = "External"
    env.mail.return_value.execute.side_effect = TimeoutError()
    await env.check()
    assert not env.posts and env.mail.call_count == 1
    env.fail.clear()
    env.team["defaultFields"]["company"] = QUO_INTERNAL_COMPANY
    await env.check()
    assert [p["to"] for p in env.posts] == [[TEAM], [ONE]]
    assert env.mail.call_count == 1


@pytest.mark.asyncio
async def test_bulk_digest_without_clipping(env):
    env.day(50)
    env.contacts = [tenant(f"{env.unit}-{i:02d}", ONE, env.end) for i in range(33)]
    await env.check()
    await env.check()
    assert env.mail.call_count == 1 and len(env.posts) > 1
    assert all(
        len(m["content"]) <= mod.SMS_SPLIT_THRESHOLD and m["to"] == [TEAM] for m in env.posts
    )
    assert sum(m["content"].count(env.unit) for m in env.posts) == 33


@pytest.mark.asyncio
async def test_automation_gates(env):
    env.contacts = [tenant(env.unit, ONE, env.end)]
    runner.is_sernia_ai_enabled.return_value = False
    await env.check()
    assert not env.requests and not env.inbox.called
    runner.is_sernia_ai_enabled.return_value = True
    await runner.run_agent_for_trigger("email", "Check inbox", {})
    assert not env.requests
    await env.check()
    count = len(env.requests)
    await run_scheduled_checks()
    assert len(env.requests) == count


@pytest.mark.asyncio
async def test_last_day_is_eligible_and_unavailable_reservations_never_send(env, monkeypatch):
    env.day(0)
    env.contacts = [tenant(env.unit, ONE, env.end)]
    with monkeypatch.context() as patch:
        patch.setattr(mod, "claim_auto_approved_sends", AsyncMock(side_effect=OSError()))
        await env.check()
    assert not env.posts and not env.mail.called
    await env.check()
    assert [p["to"] for p in env.posts] == [[TEAM], [ONE]]
    assert env.mail.call_count == 1


@pytest.mark.asyncio
async def test_old_template_history_and_invalid_contact_never_allow_custom_substitution(env):
    a = tenant(env.unit, ONE, env.end)
    b = tenant(env.unit, TWO, env.end)
    env.contacts = [a, b]
    env.history[(ONE, None)] = {
        "data": [{"direction": "outgoing", "text": templates.list_templates()[0].body}]
    }
    env.detail[b["id"]] = {**b, "id": "CT_wrong"}
    await env.check()
    assert [p["to"] for p in env.posts] == [[TEAM]]
    assert env.mail.call_count == 1


@pytest.mark.asyncio
async def test_expanded_window_catches_up_only_residents_without_an_existing_text(env):
    """A same-day manual template and a previous two-week text both count."""
    env.contacts = [tenant(env.unit, phone, env.end) for phone in (ONE, TWO, THREE)]
    template = templates.list_templates()[0].body
    env.history[(ONE, None)] = {"data": [{"direction": "outgoing", "text": template}]}
    env.history[(TWO, None)] = {
        "data": [
            {
                "direction": "outgoing",
                "text": "Automated reminder: Your lease end date has been detected to be within 2 weeks. "
                "Please setup mail-forwarding with USPS at https://moversguide.usps.com/. Thank you!",
            }
        ]
    }
    for days_left in (18, 18, 14, 1):
        env.day(days_left)
        await env.check()
    assert [p["to"] for p in env.posts] == [[TEAM], [THREE]]
    assert env.posts[-1]["content"] == template
    assert env.mail.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("interrupted", "tool_name"),
    [
        (TEAM, "lease_review_sms"),
        ("email", "lease_review_email"),
        (ONE, "send_templated_message"),
    ],
)
async def test_a_shutdown_during_a_reserved_send_is_reported(
    env, monkeypatch, interrupted, tool_name
):
    """No later check repeats a reserved send, so somebody has to look whether it arrived."""
    env.contacts = [tenant(env.unit, ONE, env.end)]
    sending = asyncio.Event()

    async def never_accepted(*args, **kwargs):
        sending.set()
        await asyncio.Event().wait()

    answer = env.http

    async def http(req):
        if req.method == "POST" and json.loads(req.content)["to"] == [interrupted]:
            await never_accepted()
        return answer(req)

    monkeypatch.setattr(env, "http", http)
    if interrupted == "email":
        monkeypatch.setattr(mod, "send_email", never_accepted)

    async def reminders(conversation_id):
        env.run_ids.add(conversation_id)
        await mod.run_lease_reminders(conversation_id)

    monkeypatch.setattr(runner, "run_lease_reminders", reminders)
    told = []

    async def tell_owner(event):
        await asyncio.sleep(0.05)  # the email takes a moment, and shutdown has to wait for it
        told.append(event.exception)

    monkeypatch.setattr(service, "handle_job_error", tell_owner)
    monkeypatch.setattr(service, "_scheduler", None)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    scheduler = service.get_scheduler()
    scheduler.start()
    scheduler.add_job(run_scheduled_checks)
    await asyncio.wait_for(sending.wait(), timeout=20)
    await service.stop_scheduler(scheduler)

    assert [type(error) for error in told] == [asyncio.CancelledError]
    assert not env.inbox.called
    async with AsyncSessionFactory() as db:
        reserved = await db.scalars(
            select(AutoApprovedSend.tool_name).where(
                AutoApprovedSend.conversation_id.in_(env.run_ids)
            )
        )
        assert tool_name in set(reserved)
