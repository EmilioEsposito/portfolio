"""Connector adapters for the shared ClickUp reads and cached custom fields."""

from __future__ import annotations

import httpx

from sernia_mcp.clients._fuzzy import fuzzy_filter_json
from sernia_mcp.config import (
    CLICKUP_MAINTENANCE_LIST_ID,
    CLICKUP_TEAM_ID,
    DEFAULT_CLICKUP_VIEW_ID,
)
from sernia_mcp.core.clickup._client import clickup_request
from sernia_mcp.core.clickup.catalog import ClickUpReads, MaintenanceFields
from sernia_mcp.core.errors import ExternalServiceError


def _provider_error(response: httpx.Response, action: str) -> str:
    raise ExternalServiceError(
        f"ClickUp API HTTP {response.status_code}{action}: {response.text[:200]}"
    )


def _catalog() -> ClickUpReads:
    return ClickUpReads(
        request=clickup_request,
        request_params=clickup_request,
        fuzzy=fuzzy_filter_json,
        team_id=CLICKUP_TEAM_ID,
        default_view_id=DEFAULT_CLICKUP_VIEW_ID,
        error=_provider_error,
    )


async def list_members_core() -> str:
    return await _catalog().clickup_list_members()


async def list_clickup_lists_core() -> str:
    return await _catalog().clickup_list_lists()


async def get_tasks_core(list_or_view_id: str | None = None) -> str:
    return await _catalog().clickup_get_tasks(list_or_view_id)


# ---------------------------------------------------------------------------
# Maintenance custom fields — fetched live from ClickUp
# ---------------------------------------------------------------------------
#
# These used to be a hardcoded dict. The field IDs in it were real, but every
# drop_down ``options`` map was placeholder data (fake option IDs like
# "opt-req-plumbing", and labels for properties/units that don't exist). The
# agent passed those straight through to ClickUp, which rejected every
# drop_down write with HTTP 400 FIELD_011 "Value must be an option index or
# uuid". Fetching from the API instead means the option UUIDs are always real
# and survive anyone editing the field options in the ClickUp UI.

_maintenance_fields_cache: tuple[float, str] | None = None


def _remember_fields(entry: tuple[float, str]) -> None:
    global _maintenance_fields_cache
    _maintenance_fields_cache = entry


async def get_maintenance_field_options_core() -> str:
    """Return the maintenance list's custom-field IDs and dropdown UUIDs.

    Fetched live from ClickUp and cached briefly. Pairs with
    ``clickup_create_task`` / ``clickup_set_task_custom_field``: drop_down
    values must be the option UUID, not the human label.
    """
    fields = MaintenanceFields(
        request=clickup_request,
        list_id=CLICKUP_MAINTENANCE_LIST_ID,
        cached=_maintenance_fields_cache,
        remember=_remember_fields,
        error=lambda response: _provider_error(response, " fetching custom fields"),
    )
    return await fields.clickup_get_maintenance_field_options()
