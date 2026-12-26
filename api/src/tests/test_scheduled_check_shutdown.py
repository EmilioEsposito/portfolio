"""A deploy stops the server in the middle of a scheduled check."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import logfire
import pytest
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


@pytest.mark.asyncio
async def test_a_shutdown_saves_the_running_check_and_reports_no_error(
    production_logging, monkeypatch
):
    asked = asyncio.Event()

    async def never_answers(request):
        asked.set()
        await asyncio.Event().wait()

    openrouter = AsyncOpenAI(
        base_url="https://openrouter.example",
        api_key="test",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(never_answers)),
    )
    model = SerniaOpenRouterModel(
        "openai/gpt-6-luna", provider=OpenRouterProvider(openai_client=openrouter)
    )

    async def conversations():
        async with AsyncSessionFactory() as session:
            return (
                await session.scalars(
                    select(AgentConversation).where(AgentConversation.id.in_(started))
                )
            ).all()

    started = []
    monkeypatch.setattr(
        runner, "run_lease_reminders", AsyncMock(side_effect=lambda cid: started.append(cid))
    )
    monkeypatch.setattr(runner, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "_trigger_cooldowns", {})
    monkeypatch.setattr(runs, "resolve_active_run_kwargs", AsyncMock(return_value={"model": model}))
    owner_is_told = AsyncMock()
    monkeypatch.setattr(service, "handle_job_error", owner_is_told)
    monkeypatch.setenv("BACKGROUND_AUTOMATION_ENABLED", "false")  # only the job added below
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    monkeypatch.setattr(index, "is_hosted", False)
    monkeypatch.setattr(index, "initialize_workspace", AsyncMock())
    monkeypatch.setattr(service, "_scheduler", None)
    scheduler = service.get_scheduler()
    startup = asyncio.get_running_loop().create_future()
    startup.set_result(None)
    app = SimpleNamespace(state=SimpleNamespace(apscheduler_startup_task=startup))
    try:
        with sernia_agent.override(native_tools=[]):
            async with index.lifespan(app):
                scheduler.start()
                scheduler.add_job(run_scheduled_checks)
                await asyncio.wait_for(asked.wait(), timeout=20)

        (saved,) = await conversations()
        assert saved.metadata_["partial"]
        assert saved.metadata_["trigger_source"] == "scheduled_check"
        assert "Scheduled inbox check" in str(saved.messages)

        await asyncio.sleep(0)
        owner_is_told.assert_not_called()
        names = [span["name"] for span in production_logging.exported_spans_as_dict()]
        assert "scheduled_trigger: check stopped by a server shutdown" in names
        assert any(name.startswith("Chat Completion") for name in names)
        assert errors(production_logging) == []
    finally:
        async with AsyncSessionFactory() as session:
            await session.execute(
                delete(AgentConversation).where(AgentConversation.id.in_(started))
            )
            await session.commit()


@pytest.mark.asyncio
async def test_other_cancelled_work_is_still_an_error(production_logging):
    with pytest.raises(asyncio.CancelledError), logfire.span("other work"):
        raise asyncio.CancelledError
    assert errors(production_logging) == ["other work"]
