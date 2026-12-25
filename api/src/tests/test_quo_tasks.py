"""Exercise Quo task writes and the real Sernia deletion gate with a synthetic model."""

import json

import httpx
import pytest
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.tools import local_mcp, quo_tools


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [frozenset(), local_mcp.TASK_WRITES])
async def test_task_lifecycle(monkeypatch, tmp_path, enabled):
    monkeypatch.setattr(local_mcp, "ENABLED", enabled)
    deps = SerniaDeps(
        db_session=None,  # type: ignore[arg-type] — these calls do not use a database
        conversation_id="synthetic",
        user_identifier="user_test",
        user_name="Pat",
        user_email="pat@serniacapital.com",
        modality="web_chat",
        workspace_path=tmp_path,
    )
    calls = []
    operations = iter(
        [
            ("quo_create_task", {"title": "Call back", "description": "Tomorrow"}),
            ("quo_update_task", {"task_id": "TK1", "change": {"completed": True}}),
            ("quo_delete_task", {"task_id": "TK1"}),
        ]
    )

    def model(messages, info):
        operation = next(operations, None)
        if operation is None:
            return ModelResponse(parts=[TextPart("Done")])
        name, args = operation
        return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=name)])

    def provider(request):
        calls.append(
            (
                request.method,
                request.url.path,
                json.loads(request.content) if request.content else None,
            )
        )
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"data": {"taskId": "TK1", "revision": "r1"}})

    async with httpx.AsyncClient(
        base_url="https://quo.test", transport=httpx.MockTransport(provider)
    ) as client:
        monkeypatch.setattr(quo_tools, "_build_quo_client", lambda: client)
        monkeypatch.setattr(
            quo_tools,
            "_load_quo_schema",
            lambda: {
                "openapi": "3.1.0",
                "info": {"title": "test", "version": "1"},
                "paths": {},
            },
        )
        agent = Agent(
            FunctionModel(model),
            deps_type=SerniaDeps,
            toolsets=[quo_tools._build_quo_toolset().prefixed("quo")],
            output_type=[str, DeferredToolRequests],
        )
        pending = await agent.run("Create, complete and delete a Quo task.", deps=deps)
        assert isinstance(pending.output, DeferredToolRequests)
        assert [call.tool_name for call in pending.output.approvals] == ["quo_delete_task"]
        assert calls == [
            ("POST", "/v1/tasks", {"title": "Call back", "description": "Tomorrow"}),
            ("POST", "/v1/tasks/TK1/complete", None),
        ]
        result = await agent.run(
            deps=deps,
            message_history=pending.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={"quo_delete_task": True}),
        )
        assert result.output == "Done"
        assert len(calls) == 3
        assert calls[-1] == ("DELETE", "/v1/tasks/TK1", None)


def test_quo_snapshot_is_self_contained_and_keeps_only_reviewed_operations():
    from scripts.quo_schema import ROUTES, project

    spec = quo_tools._load_quo_schema()
    assert project(spec) == spec
    assert {name for _, name in ROUTES.values()} == quo_tools._KEEP_TOOLS
    assert (
        {name for verb, name in ROUTES.values() if verb != "get"}
        == (quo_tools._MCP_WRITE_TOOLS)
        == {"deleteContact_v1"}
    )
    assert list(spec["paths"]["/v1/contacts/{id}"]) == ["delete"]
    assert set(spec["paths"]) == set(ROUTES)


@pytest.mark.asyncio
async def test_snapshot_contact_delete_still_requires_approval(monkeypatch, tmp_path):
    calls = []

    def provider(request):
        calls.append(request.method)
        return httpx.Response(204)

    def model(messages, info):
        names = {tool.name for tool in info.function_tools}
        assert quo_tools._KEEP_TOOLS <= names
        return ModelResponse(parts=[ToolCallPart("deleteContact_v1", {"id": "synthetic"}, "del")])

    async with httpx.AsyncClient(
        base_url="https://quo.test", transport=httpx.MockTransport(provider)
    ) as client:
        monkeypatch.setattr(quo_tools, "_build_quo_client", lambda: client)
        agent = Agent(
            FunctionModel(model),
            deps_type=SerniaDeps,
            toolsets=[quo_tools._build_quo_toolset()],
            output_type=[str, DeferredToolRequests],
        )
        run = await agent.run(
            "Delete the synthetic contact.",
            deps=SerniaDeps(
                db_session=None,  # type: ignore[arg-type]
                conversation_id="synthetic",
                user_identifier="user_test",
                user_name="Pat",
                user_email="pat@serniacapital.com",
                modality="web_chat",
                workspace_path=tmp_path,
            ),
        )
        assert isinstance(run.output, DeferredToolRequests)
        assert [call.tool_name for call in run.output.approvals] == ["deleteContact_v1"]
        assert not calls
