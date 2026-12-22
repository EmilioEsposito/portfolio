"""Real outbox transactions with synthetic contacts. Stub both providers."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update

from api.src.contact.models import Contact
from api.src.database.database import AsyncSessionFactory
from api.src.open_phone import escalate, service
from api.src.open_phone import escalation_delivery as d
from api.src.open_phone.models import EscalationAttempt, EscalationDelivery, EscalationRequest
from api.src.sernia_ai.config import QUO_SERNIA_AI_PHONE_ID

pytestmark = pytest.mark.asyncio
STAFF = ["+14125550121", "+14125550122"]
FIRST, SECOND = "+14125550131", "+14125550132"


def accepted():
    return httpx.Response(202, json={"data": {"id": "AC123", "status": "queued"}})


@pytest_asyncio.fixture
async def alerts(monkeypatch):
    calls = AsyncMock(return_value=d.Outcome("accepted"))
    texts = AsyncMock(return_value=accepted())
    error = Mock()
    monkeypatch.setattr(d.StudioClient, "send", calls)
    monkeypatch.setattr(d.StudioClient, "reconcile", AsyncMock(return_value=d.Outcome("unknown")))
    monkeypatch.setattr(service, "send_message", texts)
    monkeypatch.setattr(
        escalate, "ai_assess_for_escalation", AsyncMock(return_value=(True, "test"))
    )
    monkeypatch.setattr(d.wakeups, "wake", AsyncMock())
    monkeypatch.setattr(d.logfire, "error", error)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
    slugs = [f"test-{uuid4()}" for _ in STAFF]
    monkeypatch.setattr(escalate, "DEFAULT_ESCALATION_CONTACT_SLUGS", slugs)
    async with AsyncSessionFactory() as s, s.begin():
        for slug, number in zip(slugs, STAFF, strict=True):
            s.add(Contact(first_name="Test", last_name="Staff", slug=slug, phone_number=number))
    ids = []

    async def inbound(sender, conversation="C1", text="Synthetic incident"):
        async with AsyncSessionFactory() as s, s.begin():
            request_id = await d.enqueue_assessment(
                s,
                {
                    "event_id": str(uuid4()),
                    "from_number": sender,
                    "conversation_id": conversation,
                    "message_text": text,
                },
            )
        ids.append(request_id)
        await d.process_request(request_id)
        return await d.report(request_id)

    async def agent(conversation, numbers=None):
        source = f"agent:{conversation}:{uuid4()}"
        ids.append(d.identity(source))
        return await d.dispatch("Synthetic agent report", source_key=source, numbers=numbers)

    yield SimpleNamespace(
        inbound=inbound, agent=agent, calls=calls, texts=texts, error=error, slugs=slugs
    )

    async with AsyncSessionFactory() as s, s.begin():
        deliveries = select(EscalationDelivery.id).where(EscalationDelivery.request_id.in_(ids))
        await s.execute(
            delete(EscalationAttempt).where(EscalationAttempt.delivery_id.in_(deliveries))
        )
        await s.execute(delete(EscalationDelivery).where(EscalationDelivery.request_id.in_(ids)))
        await s.execute(delete(EscalationRequest).where(EscalationRequest.id.in_(ids)))
        await s.execute(delete(Contact).where(Contact.slug.in_(slugs)))


async def retry_now(request_id):
    async with AsyncSessionFactory() as s, s.begin():
        await s.execute(
            update(EscalationDelivery)
            .where(EscalationDelivery.request_id == request_id)
            .values(next_attempt_at=d.utcnow() - timedelta(seconds=1), lease_until=None)
        )
    await d.process_deliveries(request_id)
    return await d.report(request_id)


@pytest.mark.parametrize("first_state", ["accepted", "unknown"])
async def test_distinct_report_alerts_both_contacts_without_a_second_call(alerts, first_state):
    alerts.calls.return_value = d.Outcome(first_state)
    await alerts.inbound(FIRST)
    assert not (await alerts.inbound(FIRST, text="Following up")).staff_sms
    alerts.texts.assert_not_called()
    first, second = await asyncio.gather(alerts.inbound(SECOND), alerts.inbound(SECOND))
    assert alerts.calls.await_count == 2
    assert sorted([*first.staff_sms.values(), *second.staff_sms.values()]) == [
        "accepted",
        "accepted",
    ]
    assert sorted(call.kwargs["to_phone_number"] for call in alerts.texts.await_args_list) == STAFF
    for call in alerts.texts.await_args_list:
        assert call.kwargs["from_phone_number"] == QUO_SERNIA_AI_PHONE_ID
        assert SECOND in call.kwargs["message"] and "Synthetic incident" in call.kwargs["message"]
    assert alerts.error.call_count == 2
    assert "Synthetic incident" not in str(alerts.error.call_args_list)
    assert SECOND not in str(alerts.error.call_args_list)
    await retry_now(first.request_id)
    await retry_now(second.request_id)
    assert alerts.texts.await_count == 2
    # The same caller can raise a distinct report on a different thread.
    await alerts.inbound(SECOND, conversation="C2", text="Something urgent. " * 200)
    assert alerts.texts.await_count == 4
    assert "[report shortened]" in alerts.texts.await_args.kwargs["message"]
    assert len(alerts.texts.await_args.kwargs["message"]) < 750


async def test_agent_calls_collapse_per_conversation_and_never_text_custom_recipients(alerts):
    await alerts.agent("thread:one")
    await alerts.agent("thread:one")
    await alerts.agent("thread:other", numbers=STAFF)
    alerts.texts.assert_not_called()
    alert = await alerts.agent("thread:two")
    assert alert.accepted == 0 and set(alert.recipients.values()) == {"suppressed"}
    assert set(alert.staff_sms.values()) == {"accepted"}
    await alerts.agent("thread:two")
    assert alerts.calls.await_count == alerts.texts.await_count == 2


async def test_only_the_contact_already_called_gets_a_text(alerts):
    await alerts.agent("thread:one", numbers=STAFF[:1])
    result = await alerts.inbound(FIRST)
    assert sorted(result.recipients.values()) == ["accepted", "suppressed"]
    assert list(result.staff_sms.values()) == ["accepted"]
    assert alerts.calls.await_count == 2
    alerts.texts.assert_awaited_once()
    assert alerts.texts.await_args.kwargs["to_phone_number"] == STAFF[0]


@pytest.mark.parametrize("block", ["missing_sender", "preview"])
async def test_no_text_without_reliable_source_and_production(alerts, monkeypatch, block):
    await alerts.inbound(FIRST)
    if block == "preview":
        monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "preview")
    result = await alerts.inbound(None if block == "missing_sender" else SECOND)
    assert list(result.staff_sms.values()) == ["manual", "manual"]
    assert result.request_id in str(alerts.error.call_args_list)
    alerts.texts.assert_not_called()


@pytest.mark.parametrize("changed", [True, False])
async def test_only_definite_rejections_retry_for_the_same_staff_number(alerts, changed):
    await alerts.inbound(FIRST)
    alerts.texts.side_effect = [httpx.Response(429), accepted(), accepted()]
    result = await alerts.inbound(SECOND)
    assert sorted(result.staff_sms.values()) == ["accepted", "retry"]
    assert await d.next_due_at() is not None
    retry_phone = alerts.texts.await_args_list[0].kwargs["to_phone_number"]
    if changed:
        async with AsyncSessionFactory() as s, s.begin():
            await s.execute(
                update(Contact)
                .where(Contact.slug.in_(alerts.slugs), Contact.phone_number == retry_phone)
                .values(phone_number="+14125550141")
            )
    final = await retry_now(result.request_id)
    if changed:
        assert sorted(final.staff_sms.values()) == ["accepted", "manual"]
        assert alerts.texts.await_count == 2
    else:
        assert set(final.staff_sms.values()) == {"accepted"}
        assert alerts.texts.await_count == 3
        assert alerts.texts.await_args.kwargs["to_phone_number"] == retry_phone
    assert alerts.calls.await_count == 2


@pytest.mark.parametrize(
    "response", [httpx.ReadTimeout("synthetic"), httpx.Response(503), httpx.Response(202, json={})]
)
async def test_uncertain_text_never_reposts(alerts, response):
    await alerts.inbound(FIRST)
    alerts.texts.side_effect = [response, response]
    result = await alerts.inbound(SECOND)
    assert list(result.staff_sms.values()) == ["unknown", "unknown"]
    await retry_now(result.request_id)
    assert alerts.texts.await_count == 2


async def test_interrupted_sms_is_never_sent_again(alerts, monkeypatch):
    await alerts.inbound(FIRST)
    # Capture the committed suppression before the immediate SMS worker starts.
    with monkeypatch.context() as m:
        m.setattr(d, "process_staff_sms", AsyncMock())
        result = await alerts.inbound(SECOND)
    assert set(result.staff_sms.values()) == {"pending"}
    assert await d.next_due_at() is not None
    entered = asyncio.Barrier(2)

    async def interrupted(**kwargs):
        await asyncio.wait_for(entered.wait(), 5)
        raise asyncio.CancelledError

    alerts.texts.side_effect = interrupted
    with pytest.raises(asyncio.CancelledError):
        await d.process_deliveries(result.request_id)
    final = await retry_now(result.request_id)
    assert set(final.staff_sms.values()) == {"unknown"}
    assert alerts.texts.await_count == 2


async def test_expired_staff_sms_is_left_for_an_operator(alerts):
    await alerts.inbound(FIRST)
    alerts.texts.side_effect = httpx.ConnectError("synthetic")
    result = await alerts.inbound(SECOND)
    assert set(result.staff_sms.values()) == {"retry"}
    async with AsyncSessionFactory() as s, s.begin():
        await s.execute(
            update(EscalationRequest)
            .where(EscalationRequest.id == result.request_id)
            .values(expires_at=d.utcnow())
        )
    final = await retry_now(result.request_id)
    assert set(final.staff_sms.values()) == {"manual"}
    assert alerts.texts.await_count == 2
