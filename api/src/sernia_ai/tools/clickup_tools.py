"""
ClickUp tools — list browsing, task search, task CRUD.

Uses ClickUp REST API v2. Delete requires human-in-the-loop approval via
``requires_approval=True``. Create and update run without approval so that
automated triggers (e.g. SMS → maintenance task) can operate autonomously.
"""

import os
import re
import time
from datetime import datetime

import httpx
from pydantic_ai import FunctionToolset, RunContext

from api.src.sernia_ai.config import (
    CLICKUP_MAINTENANCE_LIST_ID,
    CLICKUP_TEAM_ID,
    DEFAULT_CLICKUP_VIEW_ID,
)
from api.src.sernia_ai.deps import SerniaDeps
from api.src.utils.fuzzy_json import fuzzy_filter_json

clickup_toolset = FunctionToolset()

CLICKUP_API_KEY = os.getenv("CLICKUP_API_KEY", "")
_BASE = "https://api.clickup.com/api/v2"


async def _clickup_request(
    method: str,
    path: str,
    *,
    json: dict | None = None,
) -> httpx.Response:
    """Send an authenticated request to the ClickUp API."""
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "Authorization": CLICKUP_API_KEY,
    }
    async with httpx.AsyncClient() as client:
        return await client.request(
            method,
            f"{_BASE}{path}",
            headers=headers,
            json=json,
            timeout=20,
        )


async def _clickup_request_params(
    method: str,
    path: str,
    *,
    params: dict | None = None,
) -> httpx.Response:
    """Send an authenticated request with query parameters to the ClickUp API."""
    headers = {
        "accept": "application/json",
        "Authorization": CLICKUP_API_KEY,
    }
    async with httpx.AsyncClient() as client:
        return await client.request(
            method,
            f"{_BASE}{path}",
            headers=headers,
            params=params,
            timeout=20,
        )


# ClickUp IDs are machine-generated, never human-readable names: list IDs are
# all digits ("901312027371") and view IDs are a hyphenated slug
# ("2ky3xg85-573"). Both always contain a digit and no whitespace.
_CLICKUP_ID_SHAPE = re.compile(r"^[A-Za-z0-9_-]+$")


def _looks_like_clickup_id(value: str) -> bool:
    """True if ``value`` could be a ClickUp list or view ID.

    Deliberately permissive — it only rejects what no ClickUp ID can be, so a
    real ID is never refused. The case it catches is the model passing a list
    or view *name* it guessed at (e.g. ``"MaintenanceRequest"``), which would
    otherwise be interpolated into ``/view/{name}/task`` and 404.
    """
    return bool(_CLICKUP_ID_SHAPE.match(value)) and any(c.isdigit() for c in value)


# ---------------------------------------------------------------------------
# Read-only tools
# ---------------------------------------------------------------------------


def _format_assignees(task: dict) -> str:
    if task.get("assignees") is None:
        return "not reported"
    return (
        ", ".join(
            f"{user.get('username') or user.get('email') or '?'} (id: {user.get('id', '?')})"
            for user in task["assignees"]
        )
        or "unassigned"
    )


@clickup_toolset.tool
async def list_members(ctx: RunContext[SerniaDeps]) -> str:
    """Look up Sernia workspace members by name or email for their ClickUp assignee IDs."""
    resp = await _clickup_request("GET", "/team")
    if resp.status_code != 200:
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:200]}"
    for team in resp.json()["teams"]:
        if str(team["id"]) == CLICKUP_TEAM_ID:
            lines = []
            for member in team["members"]:
                user = member["user"]
                lines.append(
                    f"{user.get('username') or '(unnamed)'} <{user.get('email') or '?'}> (id: {user['id']})"
                )
            return "\n".join(lines) or "No ClickUp members found in the Sernia workspace."
    return "Sernia workspace missing from the authorized ClickUp workspaces."


@clickup_toolset.tool
async def list_clickup_lists(ctx: RunContext[SerniaDeps]) -> str:
    """List all spaces, folders, and lists in the ClickUp workspace.

    Returns a formatted hierarchy with list IDs so you can target the right
    list for task creation or browsing.
    """
    # 1. Get all spaces
    resp = await _clickup_request("GET", f"/team/{CLICKUP_TEAM_ID}/space")
    if resp.status_code != 200:
        return f"ClickUp API error fetching spaces (HTTP {resp.status_code}): {resp.text[:200]}"
    spaces = resp.json().get("spaces", [])

    lines: list[str] = []
    for space in spaces:
        space_name = space.get("name", "(unnamed)")
        space_id = space["id"]
        lines.append(f"## {space_name}")

        # 2a. Folders in this space
        resp_folders = await _clickup_request("GET", f"/space/{space_id}/folder")
        if resp_folders.status_code == 200:
            for folder in resp_folders.json().get("folders", []):
                folder_name = folder.get("name", "(unnamed)")
                lines.append(f"  📁 {folder_name}")

                # 3. Lists inside each folder
                for lst in folder.get("lists", []):
                    task_count = lst.get("task_count", "?")
                    lines.append(f"    - {lst['name']} (id: {lst['id']}, tasks: {task_count})")

        # 2b. Folderless lists
        resp_lists = await _clickup_request("GET", f"/space/{space_id}/list")
        if resp_lists.status_code == 200:
            folderless = resp_lists.json().get("lists", [])
            if folderless:
                lines.append("  📁 (no folder)")
                for lst in folderless:
                    task_count = lst.get("task_count", "?")
                    lines.append(f"    - {lst['name']} (id: {lst['id']}, tasks: {task_count})")

        lines.append("")  # blank line between spaces

    return "\n".join(lines) if lines else "No spaces found."


@clickup_toolset.tool
async def get_tasks(
    ctx: RunContext[SerniaDeps],
    list_or_view_id: str | None = None,
) -> str:
    """Get tasks from a ClickUp list or view.

    Args:
        list_or_view_id: A ClickUp list ID (numeric, from list_clickup_lists) or
            view ID (hyphenated slug). Must be a real **ID** — a list or view
            *name* is rejected, so call list_clickup_lists first if you only
            know the name. Defaults to the main Sernia task view if omitted.
            This is not a task ID — to fetch a single task, use get_task.
    """
    target_id = list_or_view_id or DEFAULT_CLICKUP_VIEW_ID

    # Reject a guessed *name* before it becomes a request. ClickUp 404s on
    # /view/{name}/task, and httpx instrumentation records that 404 at error
    # level — paging the "Error-level records (non-local)" alert for a mistake
    # the model can correct itself. Fail fast with the tool to call instead.
    if not _looks_like_clickup_id(target_id):
        return (
            f"{target_id!r} is not a ClickUp ID. List IDs are all digits "
            "(e.g. '901312027371') and view IDs are a hyphenated slug "
            "(e.g. '2ky3xg85-573') — neither is a list or view name. Call "
            "list_clickup_lists to look up the real ID, or omit the argument "
            "to use the default Sernia task view."
        )

    # List IDs are numeric; view IDs contain hyphens/letters.
    if target_id.isdigit():
        response = await _clickup_request("GET", f"/list/{target_id}/task")
    else:
        response = await _clickup_request("GET", f"/view/{target_id}/task")

    if response.status_code != 200:
        return f"ClickUp API error (HTTP {response.status_code}): {response.text[:200]}"

    tasks = response.json().get("tasks", [])
    if not tasks:
        return "No tasks found."

    lines = []
    for task in tasks:
        name = task.get("name", "(untitled)")
        task_id = task.get("id", "?")
        status = task.get("status", {}).get("status", "?")
        priority = task.get("priority")
        priority_str = priority.get("priority", "none") if priority else "none"
        due_date = task.get("due_date")
        due_str = "no due date"
        if due_date:
            due_str = datetime.fromtimestamp(int(due_date) / 1000).strftime("%Y-%m-%d")
        url_link = task.get("url", "")

        lines.append(
            f"- {name} (id: {task_id})\n"
            f"  Status: {status} | Priority: {priority_str} | Due: {due_str}\n"
            f"  Assignees: {_format_assignees(task)}\n"
            f"  URL: {url_link}"
        )
    return "\n".join(lines)


# Keep a single task's description bounded so one verbose task can't flood
# the model's context.
_TASK_DESCRIPTION_MAX_CHARS = 2000


def _format_custom_field_value(field: dict) -> str | None:
    """Render a custom field's value, resolving drop-down option IDs to names."""
    value = field.get("value")
    if value is None or value == "" or value == []:
        return None
    if field.get("type") == "drop_down":
        options = (field.get("type_config") or {}).get("options") or []
        for option in options:
            if value == option.get("orderindex") or value == option.get("id"):
                return str(option.get("name", value))
    if isinstance(value, list):
        return f"{len(value)} item(s)"
    return str(value)


@clickup_toolset.tool
async def get_task(ctx: RunContext[SerniaDeps], task_id: str) -> str:
    """Get one ClickUp task by its task ID, with its description and custom fields.

    Use this to re-check a specific task you already know the ID of (e.g. one
    you just created, or one recorded in a state file). To list the tasks in a
    list or view, use get_tasks instead.

    Args:
        task_id: The ClickUp task ID (e.g. '17tm4679y54').
    """
    task_id = task_id.strip()
    if not _looks_like_clickup_id(task_id):
        return (
            f"{task_id!r} is not a ClickUp task ID. Task IDs look like "
            "'17tm4679y54'. Use search_tasks to find a task by name."
        )

    resp = await _clickup_request("GET", f"/task/{task_id}")
    if resp.status_code != 200:
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:200]}"

    task = resp.json()
    status = (task.get("status") or {}).get("status", "?")
    priority = task.get("priority")
    priority_str = priority.get("priority", "none") if priority else "none"
    due_date = task.get("due_date")
    due_str = "no due date"
    if due_date:
        due_str = datetime.fromtimestamp(int(due_date) / 1000).strftime("%Y-%m-%d")
    list_info = task.get("list") or {}

    lines = [
        f"{task.get('name', '(untitled)')} (id: {task.get('id', task_id)})",
        f"Status: {status} | Priority: {priority_str} | Due: {due_str}",
        f"Assignees: {_format_assignees(task)}",
        f"List: {list_info.get('name', '?')} (id: {list_info.get('id', '?')})",
        f"URL: {task.get('url', '')}",
    ]

    description = (task.get("text_content") or task.get("description") or "").strip()
    if description:
        if len(description) > _TASK_DESCRIPTION_MAX_CHARS:
            description = description[:_TASK_DESCRIPTION_MAX_CHARS] + " …(truncated)"
        lines.append(f"Description:\n{description}")

    field_lines = []
    for field in task.get("custom_fields") or []:
        rendered = _format_custom_field_value(field)
        if rendered is not None:
            field_lines.append(f"- {field.get('name', '?')}: {rendered}")
    if field_lines:
        lines.append("Custom fields:")
        lines.extend(field_lines)

    return "\n".join(lines)


@clickup_toolset.tool
async def search_tasks(
    ctx: RunContext[SerniaDeps],
    query: str | None = None,
    statuses: list[str] | None = None,
    assignee_ids: list[int] | None = None,
    tags: list[str] | None = None,
    list_ids: list[str] | None = None,
    space_ids: list[str] | None = None,
    include_closed: bool = False,
    due_date_gt: str | None = None,
    due_date_lt: str | None = None,
    order_by: str | None = None,
    subtasks: bool = False,
    page: int = 0,
) -> str:
    """Search tasks across the entire ClickUp workspace with filters.

    Combines server-side filters (fast, deterministic) with an optional fuzzy
    text query applied client-side to the results.

    Args:
        query: Optional text to fuzzy-match against task names, descriptions, and
            other fields. Applied client-side after API filters. Tolerates typos.
        statuses: Filter by status names (e.g. ["to do", "in progress"]).
        assignee_ids: Filter by assignee user IDs.
        tags: Filter by tag names.
        list_ids: Filter to specific lists by ID.
        space_ids: Filter to specific spaces by ID.
        include_closed: Include closed/completed tasks (default false).
        due_date_gt: Only tasks due after this ISO date (e.g. "2025-07-01").
        due_date_lt: Only tasks due before this ISO date.
        order_by: Sort field — "created", "updated", or "due_date".
        subtasks: Include subtasks in results (default false).
        page: Page number for pagination (0-indexed, 100 tasks per page).
    """
    params: dict[str, str | list[str]] = {"page": str(page)}
    if statuses:
        params["statuses[]"] = statuses
    if assignee_ids:
        params["assignees[]"] = [str(a) for a in assignee_ids]
    if tags:
        params["tags[]"] = tags
    if list_ids:
        params["list_ids[]"] = list_ids
    if space_ids:
        params["space_ids[]"] = space_ids
    if include_closed:
        params["include_closed"] = "true"
    if due_date_gt:
        dt = datetime.fromisoformat(due_date_gt)
        params["due_date_gt"] = str(int(dt.timestamp() * 1000))
    if due_date_lt:
        dt = datetime.fromisoformat(due_date_lt)
        params["due_date_lt"] = str(int(dt.timestamp() * 1000))
    if order_by:
        params["order_by"] = order_by
    if subtasks:
        params["subtasks"] = "true"

    resp = await _clickup_request_params("GET", f"/team/{CLICKUP_TEAM_ID}/task", params=params)
    if resp.status_code != 200:
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:200]}"

    tasks = resp.json().get("tasks", [])
    if not tasks:
        return "No tasks found matching the filters."

    # If a fuzzy query is provided, filter results client-side
    if query:
        return fuzzy_filter_json(tasks, query, top_n=10)

    # No query — return all results formatted
    lines = []
    for task in tasks:
        name = task.get("name", "(untitled)")
        task_id = task.get("id", "?")
        status = task.get("status", {}).get("status", "?")
        priority = task.get("priority")
        priority_str = priority.get("priority", "none") if priority else "none"
        due_date = task.get("due_date")
        due_str = "no due date"
        if due_date:
            due_str = datetime.fromtimestamp(int(due_date) / 1000).strftime("%Y-%m-%d")
        url_link = task.get("url", "")

        lines.append(
            f"- {name} (id: {task_id})\n"
            f"  Status: {status} | Priority: {priority_str} | Due: {due_str}\n"
            f"  Assignees: {_format_assignees(task)}\n"
            f"  URL: {url_link}"
        )
    result = "\n".join(lines)
    if len(tasks) == 100:
        result += f"\n\n(Page {page} — 100 tasks returned, more may exist on page {page + 1})"
    return result


# ---------------------------------------------------------------------------
# Custom field ID validation
# ---------------------------------------------------------------------------
#
# The agent copies field UUIDs out of get_maintenance_field_options. Models
# sometimes splice segments of two neighbouring UUIDs into one that doesn't
# exist (e.g. Property Address's prefix + Permission to Enter's suffix).
# ClickUp then rejects the whole write with HTTP 404 FIELD_058 / FIELD_343,
# which trips the error-level alert. Checking IDs against the list's real
# fields first lets the tool return a precise, self-correcting message
# without a failing API call. Validation fails open: if the field lookup
# itself errors, the original request proceeds unchanged.

LIST_FIELD_IDS_CACHE_TTL_SECONDS = 300
_list_field_ids_cache: dict[str, tuple[float, dict[str, str]]] = {}


async def _list_field_names_by_id(list_id: str) -> dict[str, str] | None:
    """Return ``{field_id: field_name}`` for a list, or None if lookup fails."""
    cached = _list_field_ids_cache.get(list_id)
    if cached is not None and time.monotonic() - cached[0] < LIST_FIELD_IDS_CACHE_TTL_SECONDS:
        return cached[1]
    try:
        resp = await _clickup_request("GET", f"/list/{list_id}/field")
    except httpx.HTTPError:
        return None
    if resp.status_code != 200:
        return None
    fields = {
        str(f["id"]): str(f.get("name") or "(unnamed)")
        for f in resp.json().get("fields", [])
        if f.get("id")
    }
    _list_field_ids_cache[list_id] = (time.monotonic(), fields)
    return fields


def _unknown_field_ids_message(unknown: list[str], valid: dict[str, str]) -> str:
    valid_lines = "\n".join(f"  - {name}: {field_id}" for field_id, name in valid.items())
    return (
        "Not sent to ClickUp: unknown custom field ID(s) "
        f"{', '.join(unknown)}. Copy field IDs exactly from this list's fields "
        f"(do not combine parts of different IDs):\n{valid_lines}"
    )


# ---------------------------------------------------------------------------
# Write tools (require approval)
# ---------------------------------------------------------------------------


@clickup_toolset.tool
async def create_task(
    ctx: RunContext[SerniaDeps],
    list_id: str,
    name: str,
    description: str | None = None,
    status: str | None = None,
    priority: int | None = None,
    due_date: str | None = None,
    custom_fields: list[dict] | None = None,
    assignee_ids: list[int] | None = None,
) -> str:
    """Create a new task in a ClickUp list.

    Args:
        list_id: The list to create the task in (use list_clickup_lists to find IDs).
        name: Task name.
        description: Optional task description (supports markdown).
        status: Optional status string (e.g. "to do", "in progress").
        priority: Optional priority 1-4 (1=urgent, 2=high, 3=normal, 4=low).
        due_date: Optional due date as ISO string (e.g. "2025-07-15").
        assignee_ids: ClickUp user IDs to assign. Use clickup_list_members to resolve names.
            Omit when no assignment was requested so list automations can assign the task.
        custom_fields: Optional list of custom field values. Each entry is
            ``{"id": "<field_uuid>", "value": ...}``. For drop_down fields the
            value must be the option UUID (use get_maintenance_field_options).
    """
    body: dict = {"name": name}
    if description is not None:
        body["description"] = description
    if status is not None:
        body["status"] = status
    if priority is not None:
        body["priority"] = priority
    if due_date is not None:
        # ClickUp expects millisecond Unix timestamp
        dt = datetime.fromisoformat(due_date)
        body["due_date"] = int(dt.timestamp() * 1000)
    if assignee_ids:
        body["assignees"] = assignee_ids
    if custom_fields is not None:
        valid = await _list_field_names_by_id(list_id)
        if valid is not None:
            unknown = [str(f.get("id")) for f in custom_fields if str(f.get("id")) not in valid]
            if unknown:
                return _unknown_field_ids_message(unknown, valid)
        body["custom_fields"] = custom_fields

    resp = await _clickup_request("POST", f"/list/{list_id}/task", json=body)
    if resp.status_code not in (200, 201):
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:300]}"

    data = resp.json()
    return (
        f"Task created: {data.get('name')} (id: {data.get('id')})\n"
        f"Assignees: {_format_assignees(data)}\n"
        f"URL: {data.get('url', 'N/A')}"
    )


@clickup_toolset.tool
async def update_task(
    ctx: RunContext[SerniaDeps],
    task_id: str,
    name: str | None = None,
    description: str | None = None,
    status: str | None = None,
    priority: int | None = None,
    due_date: str | None = None,
    add_assignee_ids: list[int] | None = None,
    remove_assignee_ids: list[int] | None = None,
) -> str:
    """Update an existing ClickUp task.

    Args:
        task_id: The task ID to update.
        name: New task name.
        description: New description.
        status: New status string.
        priority: New priority 1-4 (1=urgent, 2=high, 3=normal, 4=low).
        add_assignee_ids: ClickUp user IDs to add. Use clickup_list_members to resolve names.
        remove_assignee_ids: ClickUp user IDs to remove. Other assignees are preserved.
        due_date: New due date as ISO string, or empty string to clear.
    """
    body: dict = {}
    if name is not None:
        body["name"] = name
    if description is not None:
        body["description"] = description
    if status is not None:
        body["status"] = status
    if priority is not None:
        body["priority"] = priority
    if due_date is not None:
        if due_date == "":
            body["due_date"] = None
        else:
            dt = datetime.fromisoformat(due_date)
            body["due_date"] = int(dt.timestamp() * 1000)

    if add_assignee_ids or remove_assignee_ids:
        add = add_assignee_ids or []
        remove = remove_assignee_ids or []
        if set(add).intersection(remove):
            return "The same ClickUp user cannot be both added and removed."
        body["assignees"] = {"add": add, "rem": remove}

    if not body:
        return "No fields to update."

    resp = await _clickup_request("PUT", f"/task/{task_id}", json=body)
    if resp.status_code != 200:
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:300]}"

    data = resp.json()
    return (
        f"Task updated: {data.get('name')} (id: {data.get('id')})\n"
        f"Assignees: {_format_assignees(data)}\n"
        f"URL: {data.get('url', 'N/A')}"
    )


@clickup_toolset.tool
async def set_task_custom_field(
    ctx: RunContext[SerniaDeps],
    task_id: str,
    field_id: str,
    value: str | int | float | bool | dict | list | None,
) -> str:
    """Set or update a single custom field on an existing ClickUp task.

    Args:
        task_id: The task ID.
        field_id: The custom field UUID.
        value: The value to set. For drop_down fields use the option UUID.
    """
    try:
        task_resp: httpx.Response | None = await _clickup_request("GET", f"/task/{task_id}")
    except httpx.HTTPError:
        task_resp = None
    if task_resp is not None and task_resp.status_code == 200:
        list_id = (task_resp.json().get("list") or {}).get("id")
        valid = await _list_field_names_by_id(str(list_id)) if list_id else None
        if valid is not None and field_id not in valid:
            return _unknown_field_ids_message([field_id], valid)

    resp = await _clickup_request(
        "POST", f"/task/{task_id}/field/{field_id}", json={"value": value}
    )
    if resp.status_code != 200:
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:300]}"
    return f"Custom field {field_id} set on task {task_id}."


@clickup_toolset.tool(requires_approval=True)
async def delete_task(
    ctx: RunContext[SerniaDeps],
    task_id: str,
) -> str:
    """Delete a ClickUp task.

    Args:
        task_id: The task ID to delete.
    """
    resp = await _clickup_request("DELETE", f"/task/{task_id}")
    if not resp.is_success:
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:300]}"
    return f"Task {task_id} deleted."


# ---------------------------------------------------------------------------
# Maintenance list custom fields — fetched live from ClickUp
# ---------------------------------------------------------------------------
#
# These used to be a hardcoded dict. The field IDs in it were real, but every
# drop_down `options` map was placeholder data (fake option IDs like
# "opt-req-plumbing", and labels for properties/units that don't exist). The
# agent passed those straight through to ClickUp, which rejected every
# drop_down write with HTTP 400 FIELD_011 "Value must be an option index or
# uuid". Fetching from the API instead means the option UUIDs are always real
# and survive anyone editing the field options in the ClickUp UI.

MAINTENANCE_FIELD_CACHE_TTL_SECONDS = 300
_maintenance_fields_cache: tuple[float, str] | None = None


def _format_custom_fields(fields: list[dict]) -> str:
    """Render ClickUp's custom-field payload as an agent-readable reference."""
    lines: list[str] = [
        f"Maintenance list ID: {CLICKUP_MAINTENANCE_LIST_ID}",
        "",
    ]
    for field in fields:
        lines.append(
            f"**{field.get('name', '(unnamed)')}** "
            f"(id: {field.get('id')}, type: {field.get('type')})"
        )
        options = (field.get("type_config") or {}).get("options") or []
        for option in options:
            # drop_down options carry "name"; labels-type fields carry "label".
            label = option.get("name") or option.get("label") or "(unnamed)"
            lines.append(f"  - {label} → {option.get('id')}")
        lines.append("")
    return "\n".join(lines)


@clickup_toolset.tool
async def get_maintenance_field_options(ctx: RunContext[SerniaDeps]) -> str:
    """Return custom field IDs and dropdown option mappings for the maintenance list.

    Use this to build the ``custom_fields`` list when creating or updating
    maintenance tasks. For drop_down fields, the value you pass must be the
    option **UUID**, not the label.

    Fetched live from ClickUp (cached briefly), so the option UUIDs always
    match the current field configuration.

    Returns:
        A formatted reference of field names, IDs, types, and option mappings.
    """
    global _maintenance_fields_cache

    if _maintenance_fields_cache is not None:
        cached_at, cached_text = _maintenance_fields_cache
        if time.monotonic() - cached_at < MAINTENANCE_FIELD_CACHE_TTL_SECONDS:
            return cached_text

    resp = await _clickup_request("GET", f"/list/{CLICKUP_MAINTENANCE_LIST_ID}/field")
    if resp.status_code != 200:
        # Don't cache failures — the next call should retry.
        return f"ClickUp API error (HTTP {resp.status_code}): {resp.text[:300]}"

    rendered = _format_custom_fields(resp.json().get("fields", []))
    _maintenance_fields_cache = (time.monotonic(), rendered)
    return rendered
