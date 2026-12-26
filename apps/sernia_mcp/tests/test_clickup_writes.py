"""Unit tests for ``core.clickup.writes`` — create / update / set custom field.

Patches ``clickup_request`` (the shared httpx caller) so each test pins the
exact request shape sent to ClickUp's v2 API. No network.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sernia_mcp.core.errors import ExternalServiceError, ValidationError


def _ok_response(payload: dict, status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload
    return resp


def _err_response(status: int = 500, text: str = "boom") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.text = text
    resp.json.side_effect = AssertionError("should not be parsed on failure")
    return resp


# ---------------------------------------------------------------------------
# create_task_core
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_task_minimal():
    fake = AsyncMock(
        return_value=_ok_response(
            {
                "id": "abc",
                "name": "Fix sink",
                "url": "https://app.clickup.com/t/abc",
            },
            status=201,
        )
    )
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import create_task_core

        result = await create_task_core("L1", "Fix sink")

    assert "Fix sink" in result and "abc" in result
    fake.assert_awaited_once_with("POST", "/list/L1/task", json={"name": "Fix sink"})


@pytest.mark.asyncio
async def test_create_task_includes_optional_fields_and_due_date():
    fake = AsyncMock(return_value=_ok_response({"id": "x", "name": "Task", "url": "u"}))
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import create_task_core

        await create_task_core(
            "L2",
            "Task",
            description="Markdown body",
            status="in progress",
            priority=2,
            due_date="2026-04-30",
            custom_fields=[{"id": "cf1", "value": "v"}],
        )

    sent = fake.await_args.kwargs["json"]
    assert sent["name"] == "Task"
    assert sent["description"] == "Markdown body"
    assert sent["status"] == "in progress"
    assert sent["priority"] == 2
    assert isinstance(sent["due_date"], int)  # ms-since-epoch
    assert sent["custom_fields"] == [{"id": "cf1", "value": "v"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("due_date", "expected"),
    [
        # A day without a time is noon Eastern, in winter and in summer.
        ("2026-12-28", datetime(2026, 12, 28, 17, tzinfo=UTC)),
        ("2026-07-01", datetime(2026, 7, 1, 16, tzinfo=UTC)),
        # A time without an offset is Eastern. An offset is kept.
        ("2026-12-28T20:00:00", datetime(2026, 12, 29, 1, tzinfo=UTC)),
        ("2026-12-28T20:00:00-08:00", datetime(2026, 12, 29, 4, tzinfo=UTC)),
    ],
)
async def test_due_date_keeps_its_day(due_date, expected):
    """Midnight UTC is the day before in Pittsburgh, so ClickUp saved tasks a day early."""
    fake = AsyncMock(return_value=_ok_response({"id": "T1", "name": "x", "url": "u"}))
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import create_task_core, update_task_core

        await create_task_core("L1", "x", due_date=due_date)
        await update_task_core("T1", due_date=due_date)

    sent = [call.kwargs["json"]["due_date"] for call in fake.await_args_list]
    assert sent == [int(expected.timestamp() * 1000)] * 2


def test_due_day_is_the_day_in_pittsburgh():
    from sernia_mcp.core.clickup.dates import due_day

    # ClickUp saves a due date without a time as 4 AM.
    assert due_day("1798448400000") == "2026-12-28"
    # 8 PM on December 28 is already December 29 in UTC.
    assert due_day(int(datetime(2026, 12, 29, 1, tzinfo=UTC).timestamp() * 1000)) == "2026-12-28"


@pytest.mark.asyncio
async def test_search_filters_start_at_midnight_eastern():
    from sernia_mcp.core.clickup.tasks import search_tasks_core

    fake = AsyncMock(return_value=_ok_response({"tasks": []}))
    with patch("sernia_mcp.core.clickup.reads.clickup_request", fake):
        await search_tasks_core(due_date_gt="2026-12-28", due_date_lt="2026-12-29")

    params = fake.await_args.kwargs["params"]
    midnight = int(datetime(2026, 12, 28, 5, tzinfo=UTC).timestamp() * 1000)
    assert params["due_date_gt"] == str(midnight)
    assert params["due_date_lt"] == str(midnight + 24 * 3600 * 1000)


@pytest.mark.asyncio
async def test_create_task_invalid_due_date_raises_validation():
    """Bad ISO strings shouldn't reach ClickUp — fail fast with ValidationError."""
    with patch("sernia_mcp.core.clickup.writes.clickup_request", AsyncMock()) as fake:
        from sernia_mcp.core.clickup.writes import create_task_core

        with pytest.raises(ValidationError, match="ISO 8601"):
            await create_task_core("L1", "x", due_date="next Tuesday")
        fake.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_task_http_failure_raises_external_service():
    fake = AsyncMock(return_value=_err_response(500, "Internal"))
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import create_task_core

        with pytest.raises(ExternalServiceError, match="HTTP 500"):
            await create_task_core("L1", "x")


# ---------------------------------------------------------------------------
# update_task_core
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_task_with_all_fields():
    fake = AsyncMock(return_value=_ok_response({"id": "T1", "name": "Renamed", "url": "https://x"}))
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import update_task_core

        result = await update_task_core(
            "T1",
            name="Renamed",
            description="d",
            status="done",
            priority=4,
            due_date="2026-05-01",
        )

    assert "Renamed" in result
    sent = fake.await_args.kwargs["json"]
    assert set(sent.keys()) == {"name", "description", "status", "priority", "due_date"}
    assert isinstance(sent["due_date"], int)
    fake.assert_awaited_once()
    args, _ = fake.await_args
    assert args[0] == "PUT"
    assert args[1] == "/task/T1"


@pytest.mark.asyncio
async def test_update_task_due_date_empty_string_clears():
    """Per sernia_ai contract: empty string clears the due date (sends None)."""
    fake = AsyncMock(return_value=_ok_response({"id": "T1", "name": "x", "url": "u"}))
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import update_task_core

        await update_task_core("T1", due_date="")

    assert fake.await_args.kwargs["json"] == {"due_date": None}


@pytest.mark.asyncio
async def test_update_task_no_fields_returns_message_without_calling_api():
    fake = AsyncMock()
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import update_task_core

        result = await update_task_core("T1")

    assert result == "No fields to update."
    fake.assert_not_awaited()


# ---------------------------------------------------------------------------
# set_task_custom_field_core
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_custom_field_sends_post_with_value():
    fake = AsyncMock(return_value=_ok_response({"ok": True}))
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import set_task_custom_field_core

        result = await set_task_custom_field_core("T1", "field-uuid", "opt-uuid")

    assert "Custom field field-uuid set on task T1." in result
    fake.assert_awaited_once_with("POST", "/task/T1/field/field-uuid", json={"value": "opt-uuid"})


@pytest.mark.asyncio
async def test_set_custom_field_http_failure_raises():
    fake = AsyncMock(return_value=_err_response(403, "no perms"))
    with patch("sernia_mcp.core.clickup.writes.clickup_request", fake):
        from sernia_mcp.core.clickup.writes import set_task_custom_field_core

        with pytest.raises(ExternalServiceError, match="HTTP 403"):
            await set_task_custom_field_core("T1", "f", "v")


@pytest.mark.asyncio
async def test_assignee_tools_through_mcp():
    from fastmcp import Client

    from sernia_mcp.config import CLICKUP_TEAM_ID
    from sernia_mcp.server import mcp

    member = {"id": 27, "username": "Alex", "email": "alex@example.test"}
    teams = [{"id": CLICKUP_TEAM_ID, "members": [{"user": member}]}]
    read = AsyncMock(return_value=_ok_response({"teams": teams}))
    write = AsyncMock(
        return_value=_ok_response({"id": "T1", "name": "Fix sink", "assignees": [member]})
    )
    with (
        patch("sernia_mcp.core.clickup.reads.clickup_request", read),
        patch("sernia_mcp.core.clickup.writes.clickup_request", write),
    ):
        async with Client(mcp) as client:
            members = await client.call_tool("clickup_list_members", {})
            assert "Alex <alex@example.test> (id: 27)" in members.content[0].text
            created = await client.call_tool(
                "clickup_create_task", {"list_id": "L1", "name": "Fix sink", "assignee_ids": [27]}
            )
            write.assert_awaited_once_with(
                "POST", "/list/L1/task", json={"name": "Fix sink", "assignees": [27]}
            )
            assert "Assignees: Alex (id: 27)" in created.content[0].text
            await client.call_tool(
                "clickup_update_task",
                {"task_id": "T1", "add_assignee_ids": [27], "remove_assignee_ids": [39]},
            )
            write.assert_awaited_with(
                "PUT", "/task/T1", json={"assignees": {"add": [27], "rem": [39]}}
            )
