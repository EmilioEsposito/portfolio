"""Verify the hosted agent's actual tool catalog, snapshot and draft boundaries."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.src.database.database import engine
from api.src.sernia_ai import knowledge, runs
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.general_agent import sernia_agent
from api.src.sernia_knowledge import service
from api.src.sernia_mcp_host import knowledge as mcp

pytestmark = pytest.mark.asyncio


@pytest.fixture
def deps(monkeypatch, tmp_path):
    monkeypatch.setenv("SERNIA_KNOWLEDGE_BACKEND", "postgres")
    (tmp_path / "MEMORY.md").write_text("Disk marker")
    return SerniaDeps(
        db_session=None,
        conversation_id=str(uuid4()),
        user_identifier="test",
        user_name="Example",
        user_email="example@serniacapital.com",
        modality="web_chat",
        workspace_path=tmp_path,
        scheduled_inbox=True,
    )


async def test_database_run_uses_published_instructions_and_loads_playbook(deps, monkeypatch):
    async def publications(session, *, kind):
        if kind == "playbook":
            return [
                service.Published(
                    ".claude/skills/scheduled-checks/SKILL.md",
                    "Check",
                    "Schedule marker",
                    "playbook",
                    "---\nname: scheduled-checks\n---\nPublished procedure",
                    "a",
                )
            ]
        assert kind == "instruction"
        return [service.Published("MEMORY.md", "Rules", "", "instruction", "Published marker", "b")]

    monkeypatch.setattr(service, "published_documents", publications)
    seen = []

    def model(messages, info):
        seen.append((info.instructions, {t.name for t in info.function_tools}))
        if len(seen) == 1:
            return ModelResponse(
                parts=[ToolCallPart("load_capability", {"id": "scheduled-checks"})]
            )
        return ModelResponse(parts=[TextPart("done")])

    monkeypatch.setattr(
        runs, "resolve_active_run_kwargs", AsyncMock(return_value={"model": FunctionModel(model)})
    )
    with sernia_agent.override(native_tools=[]):
        result = await runs.run_agent("Review.", deps=deps, trigger_source="scheduled_check")
    initial, tools = seen[0]
    assert "Published marker" in initial and "Disk marker" not in initial
    assert "Schedule marker" in initial and "Published procedure" not in initial
    assert "Published procedure" in str(result.all_messages())
    assert "scheduled_check_status" in tools
    assert "knowledge_read" in tools and "record_observation" in tools
    assert "propose_knowledge" not in tools
    assert not any(tool.startswith("workspace_") for tool in tools)
    from api.src.sernia_ai.checkpoints import store

    snapshot = await store.latest_snapshot(run_id=result.run_id)
    assert snapshot and snapshot.messages


async def test_schedule_requires_published_procedure_and_cannot_draft(deps, monkeypatch):
    monkeypatch.setattr(service, "published_documents", AsyncMock(return_value=[]))
    with pytest.raises(RuntimeError, match="scheduled-checks"):
        await knowledge.playbooks(deps, frozenset())
    with pytest.raises(ModelRetry, match="team chat"):
        await knowledge.propose_knowledge(
            SimpleNamespace(deps=deps), "sample.md", "Draft", "Update"
        )


async def test_mcp_and_chat_propose_without_publishing(deps, monkeypatch):
    async with engine.connect() as conn:
        txn = await conn.begin()
        sessions = async_sessionmaker(
            conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        monkeypatch.setattr(mcp, "AsyncSessionFactory", sessions)
        monkeypatch.setattr(knowledge, "AsyncSessionFactory", sessions)
        api = mcp.TeamKnowledge()
        key = str(uuid4())
        slug = key + ".md"
        uri = "knowledge://" + slug
        try:
            async with sessions.begin() as db:
                base = await service.import_document(
                    db, slug=slug, kind="reference", title="Reference", content="Reference " + key
                )
                await service.import_document(
                    db,
                    slug="hidden-" + slug,
                    kind="instruction",
                    title="Private",
                    content="Private " + key,
                    visibility="private",
                )
            assert key not in await knowledge.instructions()
            assert "Private " + key not in await api.context()
            assert "Draft saved" in await api.propose(
                uri, "New text", actor="staff", old="Reference"
            )
            assert await api.read(uri) == "Reference " + key
            deps.scheduled_inbox = False
            ctx = SimpleNamespace(deps=deps)
            link = await knowledge.propose_knowledge(
                ctx, slug, "Same", "Different", base_revision_id=base.id
            )
            assert "/team/knowledge?revision=" in link
            assert await api.read(uri) == "Reference " + key
            with pytest.raises(ModelRetry):
                await knowledge.knowledge_read(ctx, "hidden-" + slug)
            with pytest.raises(ModelRetry, match="original ID"):
                await knowledge.record_observation(
                    ctx, "example", "move_out", "Unverified", "made-up"
                )
        finally:
            await txn.rollback()
