"""ClickUp reads shared by the HTTP connector and the in-process agent.

Each caller supplies its own configured workspace, requests, fuzzy matching
and provider error convention. No mutable client or auth context is shared.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import httpx

from sernia_mcp.core.clickup import format_assignees


def _format_tasks(tasks: list[dict]) -> str:
    lines: list[str] = []
    for task in tasks:
        name = task.get("name", "(untitled)")
        task_id = task.get("id", "?")
        status = task.get("status", {}).get("status", "?")
        priority = task.get("priority")
        priority_str = priority.get("priority", "none") if priority else "none"
        due_date = task.get("due_date")
        due_str = (
            datetime.fromtimestamp(int(due_date) / 1000).strftime("%Y-%m-%d")
            if due_date
            else "no due date"
        )
        url_link = task.get("url", "")
        lines.append(
            f"- {name} (id: {task_id})\n"
            f"  Status: {status} | Priority: {priority_str} | Due: {due_str}\n"
            f"  Assignees: {format_assignees(task)}\n"
            f"  URL: {url_link}"
        )
    return "\n".join(lines)


@dataclass(frozen=True)
class ClickUpReads:
    request: Callable[..., Awaitable[httpx.Response]]
    request_params: Callable[..., Awaitable[httpx.Response]]
    fuzzy: Callable[..., str]
    team_id: str
    default_view_id: str
    error: Callable[[httpx.Response, str], str]

    async def clickup_list_members(self) -> str:
        """Look up Sernia workspace members by name or email for their ClickUp assignee IDs."""
        resp = await self.request("GET", "/team")
        if resp.status_code != 200:
            return self.error(resp, "")
        for team in resp.json()["teams"]:
            if str(team["id"]) == self.team_id:
                lines = []
                for member in team["members"]:
                    user = member["user"]
                    lines.append(
                        f"{user.get('username') or '(unnamed)'} <{user.get('email') or '?'}> (id: {user['id']})"
                    )
                return "\n".join(lines) or "No ClickUp members found in the Sernia workspace."
        return "Sernia workspace missing from the authorized ClickUp workspaces."

    async def clickup_list_lists(self) -> str:
        """List all spaces, folders, and lists in the ClickUp workspace.

        Returns a formatted hierarchy with list IDs so the agent can pick the
        right list ID before calling ``clickup_create_task``.
        """
        resp = await self.request("GET", f"/team/{self.team_id}/space")
        if resp.status_code != 200:
            return self.error(resp, " fetching spaces")
        spaces = resp.json().get("spaces", [])

        lines: list[str] = []
        for space in spaces:
            space_name = space.get("name", "(unnamed)")
            space_id = space["id"]
            lines.append(f"## {space_name}")

            resp_folders = await self.request("GET", f"/space/{space_id}/folder")
            if resp_folders.status_code == 200:
                for folder in resp_folders.json().get("folders", []):
                    folder_name = folder.get("name", "(unnamed)")
                    lines.append(f"  📁 {folder_name}")
                    for lst in folder.get("lists", []):
                        task_count = lst.get("task_count", "?")
                        lines.append(f"    - {lst['name']} (id: {lst['id']}, tasks: {task_count})")

            resp_lists = await self.request("GET", f"/space/{space_id}/list")
            if resp_lists.status_code == 200:
                folderless = resp_lists.json().get("lists", [])
                if folderless:
                    lines.append("  📁 (no folder)")
                    for lst in folderless:
                        task_count = lst.get("task_count", "?")
                        lines.append(f"    - {lst['name']} (id: {lst['id']}, tasks: {task_count})")

            lines.append("")

        return "\n".join(lines) if lines else "No spaces found."

    async def clickup_get_tasks(self, list_or_view_id: str | None = None) -> str:
        """Get tasks from a ClickUp list or view.

        List IDs are numeric; view IDs contain hyphens/letters. If
        ``list_or_view_id`` is omitted, defaults to ``self.default_view_id``
        (the Sernia "Peppino View"). For broader cross-workspace search with
        fuzzy matching, prefer ``clickup_search_tasks``.
        """
        target_id = list_or_view_id or self.default_view_id

        if target_id.isdigit():
            resp = await self.request("GET", f"/list/{target_id}/task")
        else:
            resp = await self.request("GET", f"/view/{target_id}/task")

        if resp.status_code != 200:
            return self.error(resp, "")

        tasks = resp.json().get("tasks", [])
        if not tasks:
            return "No tasks found."

        return _format_tasks(tasks)

    async def clickup_search_tasks(
        self,
        query: str | None = None,
        *,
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
        """Search ClickUp tasks with filters + optional fuzzy text match."""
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
            params["due_date_gt"] = str(int(datetime.fromisoformat(due_date_gt).timestamp() * 1000))
        if due_date_lt:
            params["due_date_lt"] = str(int(datetime.fromisoformat(due_date_lt).timestamp() * 1000))
        if order_by:
            params["order_by"] = order_by
        if subtasks:
            params["subtasks"] = "true"

        resp = await self.request_params("GET", f"/team/{self.team_id}/task", params=params)
        if resp.status_code != 200:
            return self.error(resp, "")

        tasks = resp.json().get("tasks", [])
        if not tasks:
            return "No tasks found matching the filters."

        if query:
            return self.fuzzy(tasks, query, top_n=10)

        result = _format_tasks(tasks)
        if len(tasks) == 100:
            result += f"\n\n(Page {page} — 100 tasks returned, more may exist on page {page + 1})"
        return result


def format_custom_fields(list_id: str, fields: list[dict]) -> str:
    """Render ClickUp's custom-field payload as an agent-readable reference."""
    lines: list[str] = [
        f"Maintenance list ID: {list_id}",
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


@dataclass(frozen=True)
class MaintenanceFields:
    """Share the field read and rendering. Each client keeps its existing cache."""

    request: Callable[..., Awaitable[httpx.Response]]
    list_id: str
    cached: tuple[float, str] | None
    remember: Callable[[tuple[float, str]], None]
    error: Callable[[httpx.Response], str]

    async def clickup_get_maintenance_field_options(self) -> str:
        """Look up field IDs and dropdown UUIDs for the maintenance list."""
        if self.cached is not None:
            cached_at, cached_text = self.cached
            if time.monotonic() - cached_at < 300:
                return cached_text
        resp = await self.request("GET", f"/list/{self.list_id}/field")
        if resp.status_code != 200:
            return self.error(resp)
        rendered = format_custom_fields(self.list_id, resp.json().get("fields", []))
        self.remember((time.monotonic(), rendered))
        return rendered
