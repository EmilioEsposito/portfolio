"""Unattended writes are scoped to team tasks by provider metadata, never task text."""

import re
from typing import Any

import httpx
import logfire
from pydantic_ai import ModelRetry
from sernia_mcp.core.google.recipients import all_internal_emails
from sernia_mcp.core.quo import tasks as quo

from api.src.google.common.config import INTERNAL_EMAIL_DOMAIN
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.tools import clickup_tools
from api.src.team_tasks import sources

_MAX_TASKS = 10
_CLICKUP_UPDATES = {"clickup_update_task", "clickup_set_task_custom_field"}


def validate_task_path(name: str, args: dict) -> None:
    """Reject malformed URL components even on approval continuations."""
    if name == "clickup_create_task":
        if not re.fullmatch(r"[0-9]{1,24}", args.get("list_id", "")):
            raise ModelRetry("Use a numeric ClickUp list ID.")
    elif name in _CLICKUP_UPDATES or name == "clickup_delete_task":
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", args.get("task_id", "")):
            raise ModelRetry("Use a ClickUp task ID.")
        if name == "clickup_set_task_custom_field" and not re.fullmatch(
            r"[a-zA-Z0-9_-]{1,64}", args.get("field_id", "")
        ):
            raise ModelRetry("Use a ClickUp field ID.")


async def _get(path: str) -> dict:
    response = await clickup_tools._clickup_request("GET", path)
    if response.status_code != 200:
        raise ValueError("ClickUp metadata unavailable")
    return response.json()


async def _staff_ids() -> set[str]:
    """Only use the configured workspace. Guests and limited members need review."""
    data = await _get("/team")
    staff = set()
    for team in data["teams"]:
        if str(team["id"]) != clickup_tools.CLICKUP_TEAM_ID:
            continue
        for member in team["members"]:
            user = member["user"]
            uid = str(user["id"])
            email = sources.CLICKUP_TEAM_EMAIL_BY_MEMBER_ID.get(uid, user.get("email"))
            if user.get("role") in (1, 2, 3) and all_internal_emails(
                [email], INTERNAL_EMAIL_DOMAIN
            ):
                staff.add(uid)
    return staff


def _routine_field(field: dict, value: Any) -> bool:
    kind = field["type"]
    if kind in {"drop_down", "labels"}:
        options = {item["id"] for item in field["type_config"]["options"] if item.get("id")}
        if kind == "drop_down":
            return isinstance(value, str) and value in options
        return isinstance(value, list) and all(isinstance(v, str) and v in options for v in value)
    # In particular, don't let nested member, relationship or action fields
    # reach ClickUp through the raw custom_fields input.
    return kind in {
        "text",
        "short_text",
        "number",
        "date",
        "phone",
        "email",
        "url",
        "checkbox",
    } and isinstance(value, (str, int, float, bool))


async def _routine_clickup(name: str, args: dict) -> bool:
    if name == "clickup_create_task":
        list_id = args["list_id"]
        changes = args.get("custom_fields") or []
    else:
        task = await _get(f"/task/{args['task_id']}")
        # A task may also appear on lists other than its home list.
        if (
            task["id"] != args["task_id"]
            or (task.get("sharing") or {}).get("public")
            or any(
                str(entry["id"]) not in sources.CLICKUP_LISTS
                for entry in task.get("locations") or []
            )
        ):
            return False
        list_id = str(task["list"]["id"])
        changes = (
            [{"id": args["field_id"], "value": args["value"]}]
            if name == "clickup_set_task_custom_field"
            else []
        )
    if list_id not in sources.CLICKUP_LISTS:
        return False

    if changes:
        metadata = await _get(f"/list/{list_id}/field")
        fields = {f["id"]: f for f in metadata["fields"]}
        for change in changes:
            if set(change) != {"id", "value"} or change["id"] not in fields:
                return False
            if not _routine_field(fields[change["id"]], change["value"]):
                return False

    assignees = {
        str(uid)
        for key in ("assignee_ids", "add_assignee_ids", "remove_assignee_ids")
        for uid in (args.get(key) or [])
    }
    return not assignees or assignees <= await _staff_ids()


async def routine_task(name: str, args: dict, deps: SerniaDeps) -> bool:
    """Check validated tool arguments. InboxPolicy separately claims each creation's source."""
    if name in _CLICKUP_UPDATES or name == "clickup_create_task":
        try:
            if not await _routine_clickup(name, args):
                return False
        except httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError:
            logfire.warn("Cannot verify ClickUp task metadata, requesting review")
            return False
    elif name == "quo_create_task":
        if not isinstance(args.get("task"), quo.NewTask):
            return False
    elif name == "quo_update_task":
        # Quo task IDs and assignment changes are typed and workspace-scoped.
        if not isinstance(args.get("change"), quo.TaskChange):
            return False
    else:
        return False

    # No await between checking and reserving. Completing and annotating the
    # same task counts once, even when multiple calls arrive in one batch.
    target = (name.partition("_")[0], args.get("task_id") or f"new:{len(deps.inbox_tasks)}")
    if target not in deps.inbox_tasks and len(deps.inbox_tasks) >= _MAX_TASKS:
        return False
    deps.inbox_tasks.add(target)
    return True
