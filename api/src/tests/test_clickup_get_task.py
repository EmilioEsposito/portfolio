"""
Unit tests for the single-task ``get_task`` ClickUp tool.

Regression coverage for the Sernia scheduled check that failed on 2026-11-30:
with no single-task tool, the agent passed ``task_id`` to ``clickup_get_tasks``
(which only accepts ``list_or_view_id``), hit pydantic ``extra_forbidden``
validation errors until the retry limit, and the whole run aborted with
``UnexpectedModelBehavior``. No API key or network access is needed here.
"""

from unittest.mock import AsyncMock, patch

import httpx
import pytest

from api.src.sernia_ai.tools.clickup_tools import clickup_toolset, get_task


def test_get_task_is_registered_with_a_task_id_parameter():
    tool = clickup_toolset.tools["get_task"]
    assert "task_id" in tool.function_schema.json_schema["properties"]


def _response(status_code: int, payload: dict) -> httpx.Response:
    return httpx.Response(status_code, json=payload)


@pytest.mark.asyncio
async def test_get_task_formats_the_task():
    payload = {
        "id": "17tm4679y54",
        "name": "Furnace making loud sounds",
        "status": {"status": "to do"},
        "priority": None,
        "due_date": "1798448400000",
        "assignees": [{"username": "Peppino", "id": 94066437}],
        "list": {"id": "901312027371", "name": "Maintenance"},
        "url": "https://app.clickup.com/t/17tm4679y54",
        "text_content": "Tenant reports a banging noise.",
        "custom_fields": [
            {
                "name": "Property Address",
                "type": "drop_down",
                "value": 1,
                "type_config": {
                    "options": [
                        {"id": "a", "name": "320 S Mathilda St", "orderindex": 0},
                        {"id": "b", "name": "332 S Mathilda St", "orderindex": 1},
                    ]
                },
            },
            {"name": "Email", "type": "email", "value": None},
        ],
    }
    with patch(
        "api.src.sernia_ai.tools.clickup_tools._clickup_request",
        new=AsyncMock(return_value=_response(200, payload)),
    ) as mock_request:
        result = await get_task(None, "17tm4679y54")

    mock_request.assert_awaited_once_with("GET", "/task/17tm4679y54")
    assert "Furnace making loud sounds (id: 17tm4679y54)" in result
    assert "Status: to do" in result
    assert "Due: 2026-12-28" in result
    assert "Peppino (id: 94066437)" in result
    assert "Tenant reports a banging noise." in result
    assert "Property Address: 332 S Mathilda St" in result
    assert "Email" not in result


@pytest.mark.asyncio
async def test_get_task_truncates_long_descriptions():
    payload = {"id": "17tm4679y54", "name": "x", "text_content": "a" * 5000}
    with patch(
        "api.src.sernia_ai.tools.clickup_tools._clickup_request",
        new=AsyncMock(return_value=_response(200, payload)),
    ):
        result = await get_task(None, "17tm4679y54")

    assert "…(truncated)" in result
    assert len(result) < 2500


@pytest.mark.asyncio
async def test_get_task_reports_api_errors():
    with patch(
        "api.src.sernia_ai.tools.clickup_tools._clickup_request",
        new=AsyncMock(return_value=_response(404, {"err": "Task not found"})),
    ):
        result = await get_task(None, "17tm4679y54")

    assert result.startswith("ClickUp API error (HTTP 404)")


@pytest.mark.asyncio
async def test_get_task_rejects_a_name_without_calling_clickup():
    with patch(
        "api.src.sernia_ai.tools.clickup_tools._clickup_request",
        new=AsyncMock(),
    ) as mock_request:
        result = await get_task(None, "Furnace making loud sounds")

    mock_request.assert_not_called()
    assert "search_tasks" in result
