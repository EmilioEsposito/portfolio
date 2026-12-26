"""A scheduled check is cancelled: by a deploy that stops the server, or by something else."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import logfire
import pytest
import pytest_asyncio
from logfire.testing import capfire as capfire
from openai import AsyncOpenAI
from pydantic_ai.providers.openrouter import OpenRouterProvider
from sqlalchemy import delete, select

from api import index
from api.src.agent_conversations.models import AgentConversation
from api.src.apscheduler_service import service
from api.src.database.database import AsyncSessionFactory
from api.src.sernia_ai import runs
from api.src.sernia_ai.general_agent import sernia_agent
from api.src.sernia_ai.triggers import background_agent_runner as runner
from api.src.sernia_ai.triggers.scheduled_triggers import run_scheduled_checks
from api.src.utils import logfire_config
from api.src.utils.openrouter_models import SerniaOpenRouterModel


@pytest.fixture
def production_logging(capfire, monkeypatch):
    """The test exporter, with the exception callback that production configures."""

    class Configured(Exception):
        """Stops here, because the rest would change logging for all tests."""

    given = {}

    def configure(**kwargs):
        given.update(kwargs)
        raise Configured

    with monkeypatch.context() as patch:
        patch.setattr(logfire_config, "_CONFIGURED", False)
        patch.setattr(logfire_config.logfire, "configure", configure)
        with pytest.raises(Configured):
            logfire_config.ensure_logfire_configured()
    advanced = given.get("advanced")
    monkeypatch.setattr(
        logfire.DEFAULT_LOGFIRE_INSTANCE.config.advanced,
        "exception_callback",
        advanced and advanced.exception_callback,
    )
    return capfire.exporter


def errors(exporter) -> list[str]:
    return [
        span["name"]
        for span in exporter.exported_spans_as_dict()
        if span["attributes"].get("logfire.level_num", 9) >= 17
    ]


class Check:
    """A scheduled check in a running app, up to its first model request."""

    def __init__(self):
        self.asked = asyncio.Event()
        self.answer = asyncio.get_running_loop().create_future()
        self.started = []
        self.owner_is_told = AsyncMock()

    async def respond(self, request):
        self.asked.set()
        return await self.answer

    async def conversations(self):
        async with AsyncSessionFactory() as session:
            return (
                await session.scalars(
                    select(AgentConversation).where(AgentConversation.id.in_(self.started))
                )
            ).all()

    @asynccontextmanager
    async def running(self):
        startup = asyncio.get_running_loop().create_future()
        startup.set_result(None)
        app = SimpleNamespace(state=SimpleNamespace(apscheduler_startup_task=startup))
        with sernia_agent.override(native_tools=[]):
            async with index.lifespan(app):
                scheduler = service.get_scheduler()
                scheduler.start()
                scheduler.add_job(run_scheduled_checks)
                await asyncio.wait_for(self.asked.wait(), timeout=20)
                yield


@pytest_asyncio.fixture
async def check(monkeypatch):
    check = Check()
    openrouter = AsyncOpenAI(
        base_url="https://openrouter.example",
        api_key="test",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(check.respond)),
    )
    model = SerniaOpenRouterModel(
        "openai/gpt-6-luna", provider=OpenRouterProvider(openai_client=openrouter)
    )
    monkeypatch.setattr(
        runner, "run_lease_reminders", AsyncMock(side_effect=lambda cid: check.started.append(cid))
    )
    monkeypatch.setattr(runner, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "_trigger_cooldowns", {})
    monkeypatch.setattr(runs, "resolve_active_run_kwargs", AsyncMock(return_value={"model": model}))
    monkeypatch.setattr(service, "handle_job_error", check.owner_is_told)
    monkeypatch.setenv("BACKGROUND_AUTOMATION_ENABLED", "false")  # only the job of the test
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    monkeypatch.setattr(index, "is_hosted", False)
    monkeypatch.setattr(index, "initialize_workspace", AsyncMock())
    monkeypatch.setattr(service, "_scheduler", None)
    yield check
    async with AsyncSessionFactory() as session:
        await session.execute(
            delete(AgentConversation).where(AgentConversation.id.in_(check.started))
        )
        await session.commit()


STOPPED = "sernia run: scheduled check stopped by a server shutdown"


@pytest.mark.asyncio
async def test_a_shutdown_saves_the_running_check_and_reports_no_error(production_logging, check):
    async with check.running():
        pass

    (saved,) = await check.conversations()
    assert saved.metadata_["partial"]
    assert saved.metadata_["trigger_source"] == "scheduled_check"
    assert "Scheduled inbox check" in str(saved.messages)

    await asyncio.sleep(0)
    check.owner_is_told.assert_not_called()
    names = [span["name"] for span in production_logging.exported_spans_as_dict()]
    assert STOPPED in names
    assert any(name.startswith("Chat Completion") for name in names)
    assert errors(production_logging) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("shutdown_follows", [False, True])
async def test_another_cancellation_of_the_agent_is_still_reported(
    production_logging, check, monkeypatch, shutdown_follows
):
    saving = asyncio.Event()
    save = runs.save_failed_run

    async def slow_save(*args, **kwargs):
        await save(*args, **kwargs)
        saving.set()
        if shutdown_follows:
            await asyncio.Event().wait()

    monkeypatch.setattr(runs, "save_failed_run", slow_save)
    async with check.running():
        check.answer.cancel()
        await asyncio.wait_for(saving.wait(), timeout=20)
        if not shutdown_follows:
            for _ in range(100):
                if check.owner_is_told.called:
                    break
                await asyncio.sleep(0.05)
            check.owner_is_told.assert_called_once()

    check.owner_is_told.assert_called_once()
    assert isinstance(check.owner_is_told.call_args.args[0].exception, asyncio.CancelledError)
    (saved,) = await check.conversations()
    assert saved.metadata_["partial"]
    names = [span["name"] for span in production_logging.exported_spans_as_dict()]
    assert STOPPED not in names
    assert any(name.startswith("Chat Completion") for name in errors(production_logging))


@pytest.mark.asyncio
async def test_a_cancellation_queued_just_before_the_shutdown_is_still_reported(
    production_logging, check
):
    async with check.running():
        scheduler = service.get_scheduler()
        (job,) = scheduler._executors["default"]._pending_futures
        # APScheduler queues its shutdown as well, so this runs first, and the job sees neither yet.
        asyncio.get_running_loop().call_soon(job.cancel)
        await service.stop_scheduler(scheduler)

    check.owner_is_told.assert_called_once()
    (saved,) = await check.conversations()
    assert saved.metadata_["partial"]
    names = [span["name"] for span in production_logging.exported_spans_as_dict()]
    assert STOPPED not in names
    assert any(name.startswith("Chat Completion") for name in errors(production_logging))


@pytest.mark.asyncio
async def test_other_cancelled_work_is_still_an_error(production_logging):
    with pytest.raises(asyncio.CancelledError), logfire.span("other work"):
        raise asyncio.CancelledError
    assert errors(production_logging) == ["other work"]
