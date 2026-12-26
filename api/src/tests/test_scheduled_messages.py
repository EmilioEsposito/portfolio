"""Scheduled texts and emails that start late, on the real scheduler. Quo and Gmail are replaced."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from api.src.apscheduler_service import service
from api.src.google.common import service_account_auth
from api.src.google.gmail import service as gmail
from api.src.sernia_ai.tools import scheduling_tools as tools

CTX = SimpleNamespace(
    deps=SimpleNamespace(conversation_id="chat", user_email="robin@example.com"),
    tool_call_approved=False,
)


@pytest.fixture
def scheduler(monkeypatch):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    monkeypatch.setattr(service, "_scheduler", None)
    scheduler = service.get_scheduler()
    yield scheduler
    if scheduler.running:
        scheduler.shutdown(wait=False)


@pytest.fixture
def owner_is_told(monkeypatch):
    """The handler that emails the owner about a failed job."""
    handler = AsyncMock()
    monkeypatch.setattr(service, "handle_job_error", handler)
    return handler


@pytest.fixture(params=["text", "email"])
def message(request, monkeypatch):
    """A function that schedules a message, and the mock that sends it."""
    sent = AsyncMock(return_value={"id": "sent"})
    if request.param == "text":
        routing = SimpleNamespace(
            is_internal=True,
            from_phone_id="AI",
            contact_id="CT1",
            line_name="AI",
            contact_name="Robin",
        )
        monkeypatch.setattr(tools, "_build_quo_client", AsyncMock)
        monkeypatch.setattr(tools, "resolve_sms_routing", AsyncMock(return_value=routing))
        monkeypatch.setattr(tools, "deliver_sms", sent)
        call = lambda: tools.schedule_sms(CTX, "+14125550123", "The plumber is here", None)  # noqa: E731
    else:
        routing = SimpleNamespace(is_internal=True, send_as_email="", sender_display="")
        monkeypatch.setattr(tools, "resolve_email_routing", Mock(return_value=routing))
        monkeypatch.setattr(service_account_auth, "get_delegated_credentials", Mock())
        monkeypatch.setattr(gmail, "send_email", sent)
        call = lambda: tools.schedule_email(  # noqa: E731
            CTX, ["+14125550123@example.com"], "Today", "The plumber is here", None
        )

    async def schedule(due: datetime) -> None:
        monkeypatch.setattr(tools, "_parse_send_at", lambda *_: due)
        assert "scheduled to" in await call()

    return SimpleNamespace(schedule=schedule, sent=sent)


async def wait_for(mock: Mock) -> None:
    for _ in range(200):
        if mock.called:
            return
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("minutes", [0, 59])
async def test_a_message_still_goes_out_within_an_hour(scheduler, message, owner_is_told, minutes):
    await message.schedule(datetime.now(UTC) - timedelta(minutes=minutes))
    scheduler.start()
    await wait_for(message.sent)
    message.sent.assert_awaited_once()
    owner_is_told.assert_not_called()


@pytest.mark.asyncio
async def test_after_an_hour_the_owner_is_told_instead(scheduler, message, owner_is_told):
    await message.schedule(datetime(2026, 1, 5, 14, 30, tzinfo=UTC))
    scheduler.start()
    await wait_for(owner_is_told)
    message.sent.assert_not_called()
    error = str(owner_is_told.await_args.args[0].exception)
    for fact in ("+14125550123", "The plumber is here", "January 05, 2026 at 02:30 PM UTC"):
        assert fact in error


@pytest.mark.asyncio
async def test_a_message_goes_out_once_when_its_job_cannot_be_deleted(
    scheduler, message, monkeypatch
):
    delete = Mock(side_effect=RuntimeError("the database refuses writes"))
    monkeypatch.setattr(scheduler._jobstores["default"], "remove_job", delete)
    scheduler.jobstore_retry_interval = 0.02
    await message.schedule(datetime.now(UTC))
    scheduler.start()
    await asyncio.sleep(0.3)
    assert delete.call_count > 2  # The scheduler started the job each time.
    message.sent.assert_awaited_once()
