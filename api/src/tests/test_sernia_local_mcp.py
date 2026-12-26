"""Scripted team-agent turns through real in-memory MCP, with synthetic providers."""

import asyncio
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastmcp import FastMCP
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel
from sernia_mcp.core.team_reads import ShowingReads

from api.src.rental_listings.schema import RentalListing, ShowingRules
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.tools import clickup_tools as clickup
from api.src.sernia_ai.tools import local_mcp
from api.src.sernia_ai.tools import quo_tools as quo
from api.src.sernia_ai.tools import rental_listing_tools as rentals
from api.src.sernia_ai.tools import showing_tools as showings
from api.src.sernia_ai.tools import templated_message_tools as templates
from api.src.sernia_ai.tools.workspace_tools import workspace_tools_disabled

pytestmark = pytest.mark.asyncio


@pytest.fixture
def deps(tmp_path):
    return SerniaDeps(
        db_session=None,  # type: ignore[arg-type] — reads open their own sessions
        conversation_id="local-test",
        user_identifier="user_test",
        user_name="Pat",
        user_email="pat@serniacapital.com",
        modality="web_chat",
        workspace_path=tmp_path,
    )


@pytest.fixture
def calls(monkeypatch):
    """Record real dispatch. No agent can discover a callback, sibling tool or credential."""
    seen = []
    direct_call = FastMCP.call_tool

    async def call(self, name, args, **kwargs):
        if self.name != "sernia-agent-tool" or not kwargs.get("run_middleware", True):
            return await direct_call(self, name, args, **kwargs)
        (tool,) = await self.list_tools()
        assert tool.name == name
        properties = tool.parameters["properties"]
        assert set(args) <= set(properties)
        assert not {"ctx", "client", "token", "caller", "user_email", "user_identifier"} & set(
            properties
        )
        seen.append(name)
        return await direct_call(self, name, args, **kwargs)

    monkeypatch.setattr(FastMCP, "call_tool", call)
    return seen


async def test_allowlist_rejects_unreviewed_tools_and_approval_callbacks():
    assert local_mcp.configured_tools("") == frozenset()
    assert local_mcp.configured_tools(" showings_read, ,quo_get_task") == {
        "showings_read",
        "quo_get_task",
    }
    for name in (
        "*",
        "_confirm_showing_book",
        "_confirm_delete_quo_task",
        "_confirm_create_quo_contact",
        "_confirm_send_sms",
        "mass_text_tenants",
        "unknown",
    ):
        with pytest.raises(ValueError, match="unsupported"):
            local_mcp.configured_tools(f"list_message_templates,{name}")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("user_email", "pat@example.org"),
        ("user_email", "pat@evil.org@serniacapital.com"),
        ("user_identifier", " "),
        ("conversation_id", ""),
    ],
)
async def test_missing_run_identity_never_starts_a_call(field, value, deps, monkeypatch, calls):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.READS)
    request = AsyncMock()
    monkeypatch.setattr(clickup, "_clickup_request", request)
    setattr(deps, field, value)
    for ctx in (None, SimpleNamespace(deps=deps)):
        with pytest.raises(PermissionError):
            await clickup.list_members(ctx)
    request.assert_not_awaited()
    assert not calls


async def test_parallel_calls_keep_separate_clients_and_results(deps, monkeypatch, calls):
    monkeypatch.setattr(local_mcp, "ENABLED", frozenset({"showings_read"}))
    barrier = asyncio.Barrier(2)

    async def participant(name):
        from dataclasses import replace

        run = replace(deps, user_identifier=name, user_email=f"{name}@serniacapital.com")
        ctx = SimpleNamespace(deps=run)

        async def read(unit, thread):
            await asyncio.wait_for(barrier.wait(), timeout=5)
            return {"scope": run.user_identifier, "unit": unit}

        return await local_mcp.call_tool(ctx, ShowingReads(read).showings_read, unit="12-A")

    results = await asyncio.gather(participant("first"), participant("second"))
    assert [json.loads(result)["scope"] for result in results] == ["first", "second"]
    assert calls == ["showings_read", "showings_read"]
    with workspace_tools_disabled():
        assert await rentals.rental_listing_tools().get_toolset().get_tools(ctx=None) == {}
        assert await showings.showing_tools().get_toolset().get_tools(ctx=None) == {}


async def test_error_paths_never_retry_or_fall_back(deps, monkeypatch, calls):
    ctx = SimpleNamespace(deps=deps)
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.READS)
    lookup = AsyncMock(return_value=httpx.Response(429, text="try later"))
    monkeypatch.setattr(clickup, "_clickup_request", lookup)
    assert "is not a ClickUp ID" in await clickup.get_tasks(ctx, "Maintenance")
    lookup.assert_not_awaited()
    assert (
        await clickup.list_clickup_lists(ctx)
        == "ClickUp API error fetching spaces (HTTP 429): try later"
    )
    lookup.side_effect = httpx.ReadTimeout("upstream timeout")
    with pytest.raises(httpx.ReadTimeout, match="upstream timeout"):
        await clickup.list_members(ctx)
    assert lookup.await_count == 2
    refusal = showings.Refused(503, showings.team_view.UNAVAILABLE, "No access.")
    read = AsyncMock(side_effect=refusal)
    monkeypatch.setattr(showings.team_view, "read", read)
    assert await showings.showings_read(ctx) == "No access. Tell the person."
    read.assert_awaited_once()
    assert calls == ["clickup_list_lists", "clickup_list_members", "showings_read"]


async def test_full_agent_read_catalog_and_deferred_deletion_match(deps, monkeypatch, calls):
    """Compare actual model-visible schemas, values and approval behavior on both paths."""
    task = {"id": "T1", "name": "Fix café sink", "assignees": []}
    member = {"id": 1, "username": "Pat", "email": "pat@example.org"}
    team = {"id": clickup.CLICKUP_TEAM_ID, "members": [{"user": member}]}
    pages = {
        "/team": {"teams": [team]},
        f"/list/{clickup.CLICKUP_MAINTENANCE_LIST_ID}/field": {
            "fields": [{"id": "f1", "name": "Address", "type": "text"}]
        },
        f"/team/{clickup.CLICKUP_TEAM_ID}/space": {"spaces": [{"name": "Team", "id": "1"}]},
        "/space/1/folder": {"folders": []},
        "/space/1/list": {"lists": [{"name": "Repairs", "id": "13"}]},
        "/list/13/task": {"tasks": [task]},
        f"/team/{clickup.CLICKUP_TEAM_ID}/task": {"tasks": [task]},
    }

    async def request(method, path, *, params=None):
        assert method == "GET"
        if params is not None:
            assert params == {"page": "2", "assignees[]": ["1"], "include_closed": "true"}
        return httpx.Response(200, json=pages[path])

    monkeypatch.setattr(clickup, "_clickup_request", request)
    monkeypatch.setattr(clickup, "_clickup_request_params", request)
    unit = RentalListing(unit="12-A", asking_rent=1500)
    ad = rentals.zillow_ad.ZillowAd(
        url="https://ad.example.invalid",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        title="12-A",
        page_text="$1,500/mo",
    )
    rules = ShowingRules()
    change = SimpleNamespace(
        changed_at=datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC),
        changed_by="Pat",
        subject="12-A",
        snapshot={"asking_rent": 1500},
    )
    history = AsyncMock(return_value=[change])
    monkeypatch.setattr(rentals, "AsyncSessionFactory", lambda: nullcontext("session"))
    monkeypatch.setattr(rentals.service, "read_listings", AsyncMock(return_value=[unit]))
    monkeypatch.setattr(rentals.service, "read_listing", AsyncMock(return_value=unit))
    monkeypatch.setattr(rentals.zillow_ad, "read_ad", AsyncMock(return_value=ad))
    monkeypatch.setattr(rentals.service, "read_showing_rules", AsyncMock(return_value=rules))
    monkeypatch.setattr(rentals.service, "read_history", history)
    read = AsyncMock(return_value={"booked": [], "unit": "12-A"})
    monkeypatch.setattr(showings.team_view, "read", read)

    quo_task = {"taskId": "TK1", "title": "Repair", "description": "Sink"}
    contact = {
        "defaultFields": {"firstName": "Pat", "phoneNumbers": [{"value": "+15551234567"}]},
        "customFields": [{"name": "Property", "value": "12"}, {"name": "Unit #", "value": "A"}],
    }
    monkeypatch.setattr(quo, "get_all_contacts", AsyncMock(return_value=[contact]))
    calls_api = {
        "/v1/calls/AC1": {"participants": ["+15551234567"]},
        "/v1/call-summaries/AC1": {"summary": ["Synthetic summary"]},
        "/v1/call-transcripts/AC1": {
            "dialogue": [{"identifier": "+15551234567", "start": 0, "content": "x" * 80}]
        },
    }
    requests = []

    def provider(request):
        requests.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path in calls_api:
            return httpx.Response(200, json={"data": calls_api[request.url.path]})
        if request.url.path == "/v1/tasks":
            return httpx.Response(200, json={"data": [quo_task], "nextPageToken": "next"})
        return httpx.Response(200, json={"data": quo_task})

    monkeypatch.setattr(
        quo,
        "_load_quo_schema",
        lambda: {"openapi": "3.1.0", "info": {"title": "test", "version": "1"}, "paths": {}},
    )
    operations = {
        "list_message_templates": {},
        "clickup_list_members": {},
        "clickup_get_maintenance_field_options": {},
        "clickup_list_clickup_lists": {},
        "clickup_get_tasks": {"list_or_view_id": "13"},
        "clickup_search_tasks": {"assignee_ids": [1], "include_closed": True, "page": 2},
        "quo_list_tasks": {"max_results": 3, "page_token": "start"},
        "quo_get_task": {"task_id": "TK1"},
        "quo_search_contacts": {"query": "Pat"},
        "quo_get_call_details": {"call_id": "AC1", "transcript_max_chars": 35},
        "rental_listing_zillow_ad_read": {"unit": "12-A"},
        "rental_listings_read": {},
        "rental_listing_history": {"unit": "12-A", "limit": 500},
        "showings_read": {"unit": "12-A", "zillow_thread_id": "thread"},
    }

    async def run(enabled):
        monkeypatch.setattr(local_mcp, "ENABLED", enabled)
        monkeypatch.setattr(clickup, "_maintenance_fields_cache", None)
        schemas = {}
        script = iter([operations, {"quo_delete_task": {"task_id": "TK1"}}])

        def model(messages, info):
            next_calls = next(script, None)
            if next_calls is None:
                return ModelResponse(parts=[TextPart("done")])
            for tool in info.function_tools:
                schemas[tool.name] = (tool.description, tool.parameters_json_schema)
            return ModelResponse(
                parts=[
                    ToolCallPart(name, args, tool_call_id=name) for name, args in next_calls.items()
                ]
            )

        async with httpx.AsyncClient(
            base_url="https://quo.invalid", transport=httpx.MockTransport(provider)
        ) as client:
            monkeypatch.setattr(quo, "_build_quo_client", lambda: client)
            agent = Agent(
                FunctionModel(model),
                deps_type=SerniaDeps,
                toolsets=[
                    clickup.clickup_toolset.prefixed("clickup"),
                    quo._build_quo_toolset().prefixed("quo"),
                    templates.templated_message_toolset,
                    rentals.rental_listing_tools().get_toolset(),
                    showings.showing_tools().get_toolset(),
                ],
                output_type=[str, DeferredToolRequests],
            )
            result = await agent.run("Read and request deletion", deps=deps)
            assert isinstance(result.output, DeferredToolRequests)
            assert [call.tool_name for call in result.output.approvals] == ["quo_delete_task"]
            resumed = await agent.run(
                deps=deps,
                message_history=result.all_messages(),
                deferred_tool_results=DeferredToolResults(approvals={"quo_delete_task": False}),
            )
            assert resumed.output == "done"

        assert not any(name.startswith("_confirm") for name in schemas)
        assert schemas["quo_get_task"][1]["properties"]["task_id"]["pattern"].startswith("^TK")
        assert schemas["quo_list_tasks"][1]["properties"]["max_results"]["maximum"] == 100
        outputs = {
            part.tool_name: part.content
            for message in result.all_messages()
            for part in message.parts
            if isinstance(part, ToolReturnPart)
        }
        assert set(outputs) == set(operations)
        return schemas, outputs

    direct = await run(frozenset())
    assert not calls
    enabled = await run(local_mcp.READS)
    assert set(calls) == local_mcp.READS
    assert len(calls) == len(operations)
    assert enabled == direct
    _, outputs = enabled
    assert outputs["list_message_templates"] == templates.list_templates()
    assert outputs["clickup_list_members"] == "Pat <pat@example.org> (id: 1)"
    assert "Address** (id: f1, type: text)" in outputs["clickup_get_maintenance_field_options"]
    assert "Repairs (id: 13" in outputs["clickup_list_clickup_lists"]
    assert "Fix café sink" in outputs["clickup_search_tasks"] == outputs["clickup_get_tasks"]
    assert outputs["quo_list_tasks"]["nextPageToken"] == "next"
    assert outputs["quo_get_task"] == quo_task
    assert json.loads(outputs["quo_search_contacts"])["results"] == [contact]
    assert "12-A Pat" in outputs["quo_get_call_details"]
    assert "Synthetic summary" in outputs["quo_get_call_details"]
    assert "call ``get_call_details``" in outputs["quo_get_call_details"]
    expected = [
        ("GET", "/v1/tasks", {"maxResults": "3", "pageToken": "start"}),
        ("GET", "/v1/tasks/TK1", {}),
        *(("GET", path, {}) for path in calls_api),
    ]
    assert sorted(requests) == sorted(expected * 2)
    assert json.loads(outputs["rental_listing_zillow_ad_read"]) == {
        "ad": ad.model_dump(mode="json"),
        "on_file": unit.model_dump(mode="json"),
    }
    assert json.loads(outputs["rental_listings_read"])["listings"] == [unit.model_dump(mode="json")]
    assert (
        outputs["rental_listing_history"]
        == '2026-01-01 12:00 UTC, 12-A, by Pat\n{"asking_rent": 1500}'
    )
    assert history.await_count == 2
    history.assert_awaited_with("session", "12-A", limit=50)
    assert read.await_count == 2
    assert read.await_args.kwargs["zillow_thread_id"] == "thread"
    assert json.loads(outputs["showings_read"])["unit"] == "12-A"


async def test_task_write_payloads_across_transports(deps, monkeypatch, calls):
    """No live comparison. Check bodies and paths even for null and timezone-sensitive edits."""
    from sernia_mcp.core.quo import tasks

    changes = [
        tasks.TaskText(title="Call back", description="Tomorrow"),
        tasks.TaskStatus(completed=True),
        tasks.TaskStatus(completed=False),
        tasks.TaskDueDate(due_date=None),
        tasks.TaskDueDate(due_date="2027-01-01T09:00:00-05:00"),
        tasks.TaskAssignment(action="assign", user_id="US1"),
        tasks.TaskAssignment(action="unassign", user_id="US1"),
        tasks.TaskConversation(action="link", conversation_id="CN1"),
        tasks.TaskConversation(action="unlink", conversation_id="CN1"),
    ]
    creates = [
        tasks.NewTask(title="Test", description="", **link)
        for link in [
            {},
            {"conversation_id": "CN1"},
            {"activity_id": "AC1"},
            {"phone_number_id": "PN1", "due_date": "2027-01-01T09:00:00Z", "assigned_to": "US1"},
        ]
    ]
    requests = []

    def mock_quo(request):
        requests.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"data": {"taskId": "TK1", "revision": "r1"}})

    async def run(enabled):
        monkeypatch.setattr(local_mcp, "ENABLED", enabled)
        requests.clear()
        async with httpx.AsyncClient(
            base_url="https://quo.test", transport=httpx.MockTransport(mock_quo)
        ) as client:
            ctx = SimpleNamespace(deps=deps)
            tools = tasks.TaskTools(client)
            results = []
            for task in creates:
                results.append(await local_mcp.call_tool(ctx, tools.quo_create_task, task=task))
            for change in changes:
                results.append(
                    await local_mcp.call_tool(
                        ctx, tools.quo_update_task, task_id="TK1", change=change
                    )
                )
            assert len(requests) == len(creates) + len(changes)
            return requests.copy(), results

    native = await run(frozenset())
    assert not calls
    assert await run(local_mcp.TASK_WRITES) == native
    assert calls == ["quo_create_task"] * len(creates) + ["quo_update_task"] * len(changes)
    assert ("POST", "/v1/tasks/TK1/remove-due-date", b"") in requests
    assert json.loads(requests[0][2]) == {"title": "Test", "description": ""}


@pytest.mark.parametrize("name", ["quo_create_task", "quo_update_task"])
async def test_uncertain_task_write_never_retries_or_falls_back(name, deps, monkeypatch, calls):
    from sernia_mcp.core.quo import tasks

    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.configured_tools(name))
    sent = []

    def timeout(request):
        sent.append(request.method)
        raise httpx.ReadTimeout("unknown outcome", request=request)

    async with httpx.AsyncClient(
        base_url="https://quo.test", transport=httpx.MockTransport(timeout)
    ) as client:
        tool = getattr(tasks.TaskTools(client), name)
        arguments = (
            {"task": tasks.NewTask(title="Test", description="")}
            if name == "quo_create_task"
            else {"task_id": "TK1", "change": tasks.TaskText(title="Test", description="")}
        )
        with pytest.raises(PermissionError):
            await local_mcp.call_tool(None, tool, **arguments)
        assert not sent
        with pytest.raises(httpx.ReadTimeout, match="unknown outcome"):
            await local_mcp.call_tool(SimpleNamespace(deps=deps), tool, **arguments)
        assert calls == [name]
        assert sent == ["POST" if name == "quo_create_task" else "PUT"]


async def test_duplicate_transport_invocation_cannot_create_a_second_task(deps, monkeypatch):
    from fastmcp.exceptions import ToolError
    from sernia_mcp.core.quo import tasks

    original = FastMCP.call_tool

    async def repeat(client, name, arguments, **kwargs):
        if not kwargs.get("run_middleware", True):
            return await original(client, name, arguments, **kwargs)
        result = await original(client, name, arguments)
        with pytest.raises(ToolError, match="already started"):
            await original(client, name, arguments)
        return result

    create = AsyncMock(return_value={"id": "TK1"})
    monkeypatch.setattr(tasks, "create_task", create)
    monkeypatch.setattr(local_mcp, "ENABLED", frozenset({"quo_create_task"}))
    monkeypatch.setattr(FastMCP, "call_tool", repeat)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: pytest.fail())
    ) as client:
        task = tasks.NewTask(title="Synthetic", description="")
        result = await local_mcp.call_tool(
            SimpleNamespace(deps=deps), tasks.TaskTools(client).quo_create_task, task=task
        )
        assert result == {"id": "TK1"}
        create.assert_awaited_once_with(client, task)
        assert create.await_args.args[1].model_fields_set == {"title", "description"}


@pytest.mark.parametrize("outcome", ["complete", "failed", "cancelled"])
async def test_cached_server_never_retains_a_caller_or_session(outcome, deps, monkeypatch):
    """Real FastMCP, including level cancellation from an enclosing AnyIO run."""
    import gc
    import weakref

    import anyio
    from fastmcp.exceptions import ToolError

    monkeypatch.setattr(local_mcp, "ENABLED", frozenset({"showings_read"}))
    started = anyio.Event()
    finished = []
    server = local_mcp._server(ShowingReads.showings_read)
    with pytest.raises(ToolError, match="No matching"):
        await server.call_tool("showings_read", {})
    existing = asyncio.all_tasks()

    async def read(unit, thread):
        try:
            started.set()
            if outcome == "cancelled":
                await anyio.sleep_forever()
            if outcome == "failed":
                raise LookupError("synthetic provider failure")
            return "ready"
        finally:
            finished.append(unit)

    async def run():
        from dataclasses import replace

        caller = replace(deps, conversation_id="another-run")
        owner = ShowingReads(read)
        weak = weakref.ref(caller), weakref.ref(owner)

        async def invoke():
            try:
                result = await local_mcp.call_tool(
                    SimpleNamespace(deps=caller), owner.showings_read, unit="A"
                )
                assert outcome == "complete" and result == "ready"
            except LookupError:
                assert outcome == "failed"
            finally:
                assert local_mcp._invocation.get() is None

        async with anyio.create_task_group() as group:
            group.start_soon(invoke)
            await started.wait()
            if outcome == "cancelled":
                group.cancel_scope.cancel()
        return weak

    references = await asyncio.wait_for(run(), timeout=3)
    await asyncio.sleep(0)
    gc.collect()
    assert finished == ["A"]
    assert not [ref for ref in references if ref() is not None]
    assert asyncio.all_tasks() <= existing
    assert server is local_mcp._server(ShowingReads.showings_read)


@pytest.mark.parametrize("value", [{"result": "preserve me"}, {}, {"null": None, "bool": False}])
async def test_quo_json_preserves_single_result_property_and_empty_object(value, deps, monkeypatch):
    from sernia_mcp.core.quo import tasks

    monkeypatch.setattr(local_mcp, "ENABLED", frozenset({"quo_get_task"}))
    monkeypatch.setattr(tasks, "get_task", AsyncMock(return_value=value))
    async with httpx.AsyncClient() as client:
        op = tasks.TaskTools(client)
        assert (
            await local_mcp.call_tool(SimpleNamespace(deps=deps), op.quo_get_task, task_id="TK1")
            == value
        )


async def test_same_private_server_interleaves_many_users_without_leaking_errors(deps, monkeypatch):
    from dataclasses import replace

    from pydantic_ai.exceptions import ApprovalRequired

    monkeypatch.setattr(local_mcp, "ENABLED", frozenset({"showings_read"}))
    ready = asyncio.Barrier(40)

    async def request(index):
        user = replace(
            deps, conversation_id=str(index), user_email=f"actor{index}@serniacapital.com"
        )
        expected = ApprovalRequired(metadata={"request": index})

        async def read(unit, thread):
            await ready.wait()
            if index % 2:
                raise expected
            return {"viewer": user.user_email, "unit": unit}

        try:
            value = await local_mcp.call_tool(
                SimpleNamespace(deps=user), ShowingReads(read).showings_read, unit=str(index)
            )
        except ApprovalRequired as err:
            assert err is expected and index % 2
        else:
            assert not index % 2
            assert json.loads(value) == {"viewer": user.user_email, "unit": str(index)}

    await asyncio.wait_for(asyncio.gather(*(request(i) for i in range(40))), timeout=8)


@pytest.mark.parametrize("transport", [False, True])
@pytest.mark.parametrize("approval", [True, False])
async def test_internal_contact_waits_for_explicit_approval(
    deps, calls, monkeypatch, transport, approval
):
    """An internal status may permit SMS access. Never let tool input supply a decision."""
    monkeypatch.setattr(
        local_mcp, "ENABLED", frozenset({"quo_create_contact"}) if transport else frozenset()
    )
    posted = []
    invalidations = []

    def provider(request):
        assert request.method == "POST" and request.url.path == "/v1/contacts"
        posted.append(json.loads(request.content))
        return httpx.Response(201, json={"data": {"id": "synthetic"}})

    monkeypatch.setattr(quo, "invalidate_contact_cache", lambda: invalidations.append(True))
    monkeypatch.setattr(
        quo,
        "_load_quo_schema",
        lambda: {"openapi": "3.1.0", "info": {"title": "test", "version": "1"}, "paths": {}},
    )
    fields = {
        "first_name": "Dana",
        "last_name": "Example",
        "phone_numbers": [{"value": "+15551230000"}, {"value": "+15551230001"}],
        "tags": ["Test"],
        "custom_fields": [{"key": "key", "value": None}],
    }
    company = "  " + quo.QUO_INTERNAL_COMPANY.swapcase() + " "
    operations = iter([dict(fields, company="Vendor"), dict(fields, company=company)])

    def model(messages, info):
        args = next(operations, None)
        if args is None:
            return ModelResponse(parts=[TextPart("done")])
        definition = next(t for t in info.function_tools if t.name == "quo_create_contact")
        assert "approved" not in definition.parameters_json_schema["properties"]
        return ModelResponse(
            parts=[ToolCallPart("quo_create_contact", args, tool_call_id=args["company"].strip())]
        )

    async with httpx.AsyncClient(
        base_url="https://quo.test", transport=httpx.MockTransport(provider)
    ) as client:
        monkeypatch.setattr(quo, "_build_quo_client", lambda: client)
        agent = Agent(
            FunctionModel(model),
            deps_type=SerniaDeps,
            toolsets=[quo._build_quo_toolset().prefixed("quo")],
            output_type=[str, DeferredToolRequests],
        )
        pending = await agent.run("Create two contacts", deps=deps)
        assert isinstance(pending.output, DeferredToolRequests)
        (item,) = pending.output.approvals
        assert item.tool_name == "quo_create_contact"
        assert item.args_as_dict()["company"] == company
        assert len(posted) == 1 and posted[0]["defaultFields"]["company"] == "Vendor"
        assert calls == (["quo_create_contact"] if transport else [])
        result = await agent.run(
            deps=deps,
            message_history=pending.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={item.tool_call_id: approval}),
        )
        assert result.output == "done"
    assert len(posted) == len(invalidations) == 1 + int(approval)
    assert calls == (["quo_create_contact"] * len(posted) if transport else [])
    if approval:
        external, internal = posted
        assert internal["defaultFields"] == {**external["defaultFields"], "company": company}
        assert internal["customFields"] == external["customFields"]


async def test_thread_reads_group_mismatch_inbox_and_fallback(deps, calls, monkeypatch):
    """A group lookup must not silently substitute 1:1 messages for group history."""
    a, b = "+14125550123", "+14125550124"
    ctx = SimpleNamespace(deps=deps)
    group = {
        "id": "CNgroup",
        "participants": [b, a],
        "phoneNumberId": quo.QUO_SERNIA_AI_PHONE_ID,
        "lastActivityAt": "2025-04-10T15:00:00Z",
    }
    events = AsyncMock(
        return_value=[
            {
                "id": "ACgroup",
                "text": "Verified group message",
                "direction": "incoming",
                "from": a,
                "createdAt": "2025-04-10T15:00:00Z",
            }
        ]
    )
    monkeypatch.setattr(quo, "_fetch_group_thread_from_events_table", events)
    monkeypatch.setattr(
        quo,
        "get_all_contacts",
        AsyncMock(
            return_value=[
                {
                    "defaultFields": {
                        "company": quo.QUO_INTERNAL_COMPANY,
                        "phoneNumbers": [a],
                        "firstName": "Dana",
                    }
                },
                {"defaultFields": {"phoneNumbers": [{"value": b}], "firstName": "Sam"}},
            ]
        ),
    )
    requests = []

    def provider(request):
        requests.append(str(request.url))
        p = request.url.params
        if request.url.path == "/v1/conversations":
            return httpx.Response(200, json={"data": [group]})
        if len(p.get_list("participants")) == 2:
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "ACprivate", "conversationId": "CNprivate", "text": "Private"}]
                },
            )
        assert p["phoneNumberId"] == quo.QUO_SERNIA_AI_PHONE_ID
        assert p["maxResults"] == "100"
        return httpx.Response(200, json={"data": []})

    async def run(selection):
        monkeypatch.setattr(local_mcp, "ENABLED", selection)
        requests.clear()
        async with httpx.AsyncClient(
            base_url="https://quo.test", transport=httpx.MockTransport(provider)
        ) as client:
            tools = quo._thread_reads(client)
            invalid = await local_mcp.call_tool(
                ctx, tools.quo_get_thread_messages, phone_number=[a, "bad"]
            )
            assert invalid.startswith("Invalid phone number") and not requests
            own = await local_mcp.call_tool(
                ctx, tools.quo_get_thread_messages, phone_number=a, max_results=383
            )
            thread = await local_mcp.call_tool(
                ctx, tools.quo_get_thread_messages, phone_number=[b, a, a], inbox="ai"
            )
            listing = await local_mcp.call_tool(
                ctx, tools.quo_list_active_sms_threads, max_results=5
            )
            return sorted(requests), own, thread, listing

    direct = await run(frozenset())
    assert not calls
    in_memory = await run(local_mcp.THREAD_READS)
    assert in_memory == direct
    assert calls == ["quo_get_thread_messages"] * 3 + ["quo_list_active_sms_threads"]
    assert "Verified group message" in in_memory[2] and "Private" not in in_memory[2]
    assert "STALE" in in_memory[3] and "Dana" in in_memory[3]
    assert events.await_count == 2
    events.assert_awaited_with("CNgroup", max_results=20)


async def test_clickup_writes_preserve_field_checks_and_unassigned_tasks(deps, calls, monkeypatch):
    seen = []
    ctx = SimpleNamespace(deps=deps)

    async def request(method, path, **kwargs):
        seen.append((method, path, kwargs.get("json")))
        if path == "/task/T1" and method == "GET":
            return httpx.Response(200, json={"list": {"id": "L1"}})
        if path.endswith("/field"):
            return httpx.Response(200, json={"fields": [{"id": "CF1", "name": "Unit"}]})
        return httpx.Response(200, json={"id": "T1", "name": "Fix sink"})

    monkeypatch.setattr(clickup, "_clickup_request", request)
    monkeypatch.setattr(clickup, "_list_field_ids_cache", {})

    async def run(selection):
        monkeypatch.setattr(local_mcp, "ENABLED", selection)
        clickup._list_field_ids_cache.clear()
        seen.clear()
        responses = [
            await clickup.create_task(ctx, "L1", "Fix sink"),
            await clickup.create_task(ctx, "L1", "Fix sink", custom_fields=[{"id": "typo"}]),
            await clickup.create_task(
                ctx,
                "L1",
                "Fix sink",
                custom_fields=[{"id": "CF1", "value": "Café"}],
                assignee_ids=[8],
                due_date="2027-02-01",
            ),
            await clickup.update_task(
                ctx,
                "T1",
                name="Fix sink",
                due_date="",
                add_assignee_ids=[1],
                remove_assignee_ids=[7],
            ),
            await clickup.update_task(ctx, "T1", add_assignee_ids=[2], remove_assignee_ids=[2]),
            await clickup.set_task_custom_field(ctx, "T1", "typo", "no"),
        ]
        for value in [False, 0, 1.25, "0", None, {"add": [2]}, ["a"]]:
            responses.append(await clickup.set_task_custom_field(ctx, "T1", "CF1", value))
        return responses, json.dumps(seen, ensure_ascii=False)

    direct = await run(frozenset())
    assert not calls
    assert await run(local_mcp.CLICKUP_WRITES) == direct
    assert set(calls) == local_mcp.CLICKUP_WRITES
    assert seen[0] == ("POST", "/list/L1/task", {"name": "Fix sink"})
    assert "unknown custom field" in direct[0][1] and "unknown custom field" in direct[0][5]
    assert "both added and removed" in direct[0][4]
    writes = [row for row in seen if row[0] in {"POST", "PUT"}]
    assert len(writes) == 10
    # Noon in Pittsburgh, so ClickUp keeps the day.
    noon = datetime(2027, 2, 1, 17, tzinfo=UTC)
    assert writes[1][2]["due_date"] == int(noon.timestamp() * 1000)
    assert writes[2][2]["due_date"] is None
    assert writes[2][2]["assignees"] == {"add": [1], "rem": [7]}
    assert writes[3][2]["value"] is False and type(writes[4][2]["value"]) is int
    assert writes[7][2]["value"] is None


@pytest.mark.parametrize("transport", [False, True])
@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize(
    "outcome", ["accepted", "lead", "denied", "timeout", "partial", "reclassified", "switched_line"]
)
async def test_sms_gate_and_context_follow_confirmed_delivery(
    deps, calls, monkeypatch, transport, group, outcome
):
    """Real approval suspension and resumption, no live traffic even on failure."""
    monkeypatch.setattr(local_mcp, "ENABLED", {"quo_send_sms"} if transport else set())
    posted = []
    seed = AsyncMock()
    find_group = AsyncMock(return_value={"id": "CNdemo"})
    monkeypatch.setattr(quo, "_seed_sms_conversation", seed)
    monkeypatch.setattr(quo, "_find_group_conversation", find_group)
    phones = ["+14125550110", "+14125550111"] if group else ["+14125550110"]
    contacts = {phone: {"defaultFields": {"firstName": "Test"}} for phone in phones}
    if outcome == "lead":
        # A Lead always needs external review, including on an old team-company record.
        contacts[phones[0]]["defaultFields"].update(company=quo.QUO_INTERNAL_COMPANY, role="Lead")

    async def lookup(phone, client):
        return contacts.get(phone)

    monkeypatch.setattr(quo, "find_contact_by_phone", lookup)
    monkeypatch.setattr(
        quo,
        "_load_quo_schema",
        lambda: {"openapi": "3.1.0", "info": {"title": "test", "version": "1"}, "paths": {}},
    )

    def provider(request):
        assert request.method == "POST" and request.url.path == "/v1/messages"
        posted.append(json.loads(request.content))
        if outcome == "timeout":
            raise httpx.ReadTimeout("No receipt")
        if outcome == "partial" and len(posted) == 2:
            return httpx.Response(503)
        return httpx.Response(202)

    message = "Test message. " * 45
    args = {"to": phones if group else phones[0], "message": message, "context": "Private context"}
    steps = iter([ModelResponse(parts=[ToolCallPart("quo_send_sms", args, "review")])])

    def model(messages, info):
        return next(steps, ModelResponse(parts=[TextPart("done")]))

    async with httpx.AsyncClient(
        base_url="https://quo.test", transport=httpx.MockTransport(provider)
    ) as client:
        monkeypatch.setattr(quo, "_build_quo_client", lambda: client)
        agent = Agent(
            FunctionModel(model),
            deps_type=SerniaDeps,
            toolsets=[quo._build_quo_toolset().prefixed("quo")],
            output_type=[str, DeferredToolRequests],
        )
        pending = await agent.run("Send a message", deps=deps)
        assert isinstance(pending.output, DeferredToolRequests)
        assert [call.tool_call_id for call in pending.output.approvals] == ["review"]
        assert not posted and not calls
        if outcome == "switched_line":
            for item in contacts.values():
                item["defaultFields"]["company"] = quo.QUO_INTERNAL_COMPANY
        if outcome == "reclassified":
            if group:
                contacts[phones[0]]["defaultFields"]["company"] = quo.QUO_INTERNAL_COMPANY
            else:
                del contacts[phones[0]]
        result = await agent.run(
            deps=deps,
            message_history=pending.all_messages(),
            deferred_tool_results=DeferredToolResults(approvals={"review": outcome != "denied"}),
        )
    assert result.output == "done"
    returned = [p for m in result.new_messages() for p in m.parts if isinstance(p, ToolReturnPart)]
    assert len(returned) == 1
    count = {
        "accepted": 2,
        "lead": 2,
        "denied": 0,
        "timeout": 1,
        "partial": 2,
        "reclassified": 0,
        "switched_line": 0,
    }[outcome]
    assert len(posted) == count
    assert calls == (["quo_send_sms"] if transport and count else [])
    assert all(
        p["from"] == quo.QUO_SHARED_EXTERNAL_PHONE_ID
        and p["to"] == phones
        and "Private context" not in p["content"]
        for p in posted
    )
    if outcome in {"accepted", "lead"}:
        assert [p["content"] for p in posted] == quo.split_sms(message)
        seed.assert_awaited_once()
        assert seed.await_args.args == (phones[0], message, "Private context")
        if group:
            assert seed.await_args.kwargs["conv_id"] == "ai_sms_group_CNdemo"
            find_group.assert_awaited_once_with(client, phones, quo.QUO_SHARED_EXTERNAL_PHONE_ID)
        assert "message sent" in returned[0].content.lower()
    else:
        seed.assert_not_awaited()
        find_group.assert_not_awaited()
        if outcome in {"timeout", "partial"}:
            assert (
                f"part {count}/2" in returned[0].content
                and "Check the thread" in returned[0].content
            )
