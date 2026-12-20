"""Both adapters share one database. Neither can borrow the other's authority."""

import json

import pytest
from pydantic_ai import DeferredToolRequests, DeferredToolResults
from pydantic_ai.models.function import FunctionModel
from sernia_mcp.core import rental_listings as connector
from sernia_mcp.core.errors import ExternalServiceError

from api.src.sernia_ai.general_agent import sernia_agent
from api.src.sernia_ai.tools import local_mcp
from api.src.tests import test_rental_listing_tools as agent_tests
from api.src.tests import test_sernia_mcp_operations as embedded_tests
from api.src.tests.test_rental_listings import LISTING

clerk = embedded_tests.clerk
embedded = embedded_tests.embedded
session = embedded_tests.session


@pytest.mark.asyncio
@pytest.mark.usefixtures("session", "embedded")
async def test_connector_and_agent_share_data_but_keep_identity_and_approvals(
    monkeypatch, tmp_path, clerk
):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.READS)
    token = embedded_tests.TOKEN
    original = LISTING.model_dump(mode="json")
    await connector.save_listing(token, connector.ListingPlan(original, None, []))
    assert clerk.seen == [["oauth_token"]]

    deps = agent_tests._deps(tmp_path)
    change = {"unit": LISTING.unit, "add_internal_notes": ["Lease start can move to June 15"]}
    script = agent_tests._Script(
        agent_tests.LOAD,
        ("rental_listings_read", {}),
        ("rental_listing_history", {"unit": LISTING.unit}),
        ("rental_listing_update", change),
    )
    with sernia_agent.override(native_tools=[]):
        paused = await sernia_agent.run(
            "Read and update the listing", deps=deps, model=FunctionModel(script)
        )
        assert not any(name.startswith("rental_listing") for name in script.tools[0])
        assert all(not any("_confirm_" in name for name in step) for step in script.tools)
        seen = agent_tests._returns(paused.all_messages())
        assert json.loads(seen["rental_listings_read"])["listings"] == [original]
        assert "Pat Example" in seen["rental_listing_history"]
        assert isinstance(paused.output, DeferredToolRequests)
        (approval,) = paused.output.approvals
        assert approval.tool_name == "rental_listing_update" and approval.args_as_dict() == change
        assert clerk.seen == [["oauth_token"]]
        assert (await connector.read_rental_data(token))["listings"] == [original]
        with pytest.raises(ExternalServiceError, match="HTTP 401"):
            await connector.read_rental_data("browser-session")

        resumed = await sernia_agent.run(
            deps=deps,
            message_history=paused.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={approval.tool_call_id: True}),
            model=FunctionModel(script),
        )
        assert resumed.output == "done"

    assert clerk.seen == [["oauth_token"]] * 2
    latest, initial = await connector.read_history(token, LISTING.unit, 10)
    assert latest["snapshot"]["internal_notes"][-1] == change["add_internal_notes"][0]
    assert latest["source"] == deps.conversation_id
    assert latest["changed_by"] == f"{deps.user_name} (via Sernia AI)"
    assert initial["source"] == "Sernia MCP"
    assert initial["changed_by"] == f"Pat Example <{embedded_tests.PAT}>"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_memory_and_skills_are_bound_to_the_run_even_with_same_conversation_id(
    monkeypatch, tmp_path, enabled
):
    import asyncio
    from unittest.mock import AsyncMock

    from pydantic_ai.messages import InstructionDeltaPart

    from api.src.sernia_ai.memory import git_sync

    pull = AsyncMock()
    monkeypatch.setattr(git_sync, "pull_workspace", pull)
    monkeypatch.setattr(local_mcp, "ENABLED", {"read_resource"} if enabled else set())
    calls = []
    dispatch = local_mcp.call_tool

    async def record(ctx, tool, **kwargs):
        calls.append((ctx.deps.workspace_path, tool.__name__, kwargs))
        return await dispatch(ctx, tool, **kwargs)

    monkeypatch.setattr(local_mcp, "call_tool", record)
    for key in ("first", "second"):
        root = tmp_path / key
        skill = root / ".claude/skills/review"
        skill.mkdir(parents=True)
        (root / "MEMORY.md").write_text(f"memory-{key}")
        (skill / "SKILL.md").write_text(
            f"---\nname: review\ndescription: catalog-{key}\n---\n\nbody-{key}\n"
        )
        (skill.parent / "linked").symlink_to(skill, target_is_directory=True)
        hidden = skill.parent / "hidden"
        hidden.mkdir()
        (hidden / "SKILL.md").symlink_to(tmp_path / "outside.md")
    (tmp_path / "outside.md").write_text("---\nname: hidden\ndescription: outside-content\n---\n")

    async def run(key, other, memory):
        deps = agent_tests._deps(tmp_path / key)
        script = agent_tests._Script(("load_capability", {"id": "review"}))
        result = await sernia_agent.run("Review", deps=deps, model=FunctionModel(script))
        assert result.output == "done"
        for prompt in script.instructions:
            assert memory in prompt and f"catalog-{key}" in prompt
            assert f"memory-{other}" not in prompt and f"catalog-{other}" not in prompt
            assert "outside-content" not in prompt
        loaded = [
            part.content
            for message in result.all_messages()
            for part in message.parts
            if isinstance(part, InstructionDeltaPart)
        ]
        assert any(f"body-{key}" in text for text in loaded)
        assert all(f"body-{other}" not in text for text in loaded)
        assert memory in deps.instruction_snapshots["inject_memory"]

    with sernia_agent.override(native_tools=[]):
        await asyncio.gather(
            run("first", "second", "memory-first"), run("second", "first", "memory-second")
        )
        (tmp_path / "first/MEMORY.md").write_text("fresh-snapshot")
        await run("first", "second", "fresh-snapshot")
    assert pull.await_count == 2
    assert len(calls) == (3 if enabled else 0)
    assert all(
        name == "read_resource" and args == {"uri": "memory://current"} for _, name, args in calls
    )
