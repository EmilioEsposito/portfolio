"""ClickUp write operations shared by the private connector and Sernia AI.

Each caller binds the transport and the way it reports failures. The agent
also checks custom field IDs against the list before submitting a request.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from sernia_mcp.core.clickup import format_assignees
from sernia_mcp.core.clickup._client import clickup_request
from sernia_mcp.core.errors import ExternalServiceError, ValidationError


def _due_date_to_ms(due_date: str) -> int:
    """Convert an ISO date string to ClickUp's required ms-since-epoch."""
    try:
        dt = datetime.fromisoformat(due_date)
    except ValueError as exc:
        raise ValidationError(
            f"due_date must be ISO 8601 (e.g. '2026-04-30' or "
            f"'2026-04-30T17:00:00'); got {due_date!r}"
        ) from exc
    return int(dt.timestamp() * 1000)


def _provider_error(response: httpx.Response) -> str:
    raise ExternalServiceError(f"ClickUp API HTTP {response.status_code}: {response.text[:300]}")


def _conflict(message: str) -> str:
    raise ValidationError(message)


@dataclass(frozen=True)
class ClickUpWrites:
    request: Callable[..., Awaitable[httpx.Response]]
    error: Callable[[httpx.Response], str] = _provider_error
    invalid: Callable[[str], str] = _conflict
    due_ms: Callable[[str], int] = _due_date_to_ms
    check_fields: Callable[[str, list[dict]], Awaitable[str | None]] | None = None
    check_task: Callable[[str, str], Awaitable[str | None]] | None = None

    async def clickup_create_task(
        self,
        list_id: str,
        name: str,
        *,
        description: str | None = None,
        status: str | None = None,
        priority: int | None = None,
        due_date: str | None = None,
        custom_fields: list[dict] | None = None,
        assignee_ids: list[int] | None = None,
    ) -> str:
        """Create a new task in a ClickUp list.

        Args:
            list_id: The list to create the task in.
            name: Task name.
            description: Optional task description (markdown supported).
            status: Optional status string.
            priority: Optional 1-4 (1=urgent, 2=high, 3=normal, 4=low).
            due_date: Optional ISO date or datetime.
            assignee_ids: ClickUp user IDs to assign. Use clickup_list_members to resolve names.
                Omit when no assignment was requested so list automations can assign the task.
            custom_fields: Optional ``[{"id": "<uuid>", "value": ...}]`` list.
        """
        body: dict = {"name": name}
        if description is not None:
            body["description"] = description
        if status is not None:
            body["status"] = status
        if priority is not None:
            body["priority"] = priority
        if due_date is not None:
            body["due_date"] = self.due_ms(due_date)
        if assignee_ids:
            body["assignees"] = assignee_ids
        if custom_fields is not None:
            if self.check_fields:
                error = await self.check_fields(list_id, custom_fields)
                if error:
                    return error
            body["custom_fields"] = custom_fields

        resp = await self.request("POST", f"/list/{list_id}/task", json=body)
        if resp.status_code not in (200, 201):
            return self.error(resp)

        data = resp.json()
        return (
            f"Task created: {data.get('name')} (id: {data.get('id')})\n"
            f"Assignees: {format_assignees(data)}\n"
            f"URL: {data.get('url', 'N/A')}"
        )

    async def clickup_update_task(
        self,
        task_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        status: str | None = None,
        priority: int | None = None,
        due_date: str | None = None,
        add_assignee_ids: list[int] | None = None,
        remove_assignee_ids: list[int] | None = None,
    ) -> str:
        """Update an existing ClickUp task.

        Pass empty string for ``due_date`` to CLEAR the due date. Pass None to
        leave it unchanged.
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
            body["due_date"] = None if due_date == "" else self.due_ms(due_date)

        if add_assignee_ids or remove_assignee_ids:
            add = add_assignee_ids or []
            remove = remove_assignee_ids or []
            if set(add).intersection(remove):
                return self.invalid("The same ClickUp user cannot be both added and removed.")
            body["assignees"] = {"add": add, "rem": remove}

        if not body:
            return "No fields to update."

        resp = await self.request("PUT", f"/task/{task_id}", json=body)
        if resp.status_code != 200:
            return self.error(resp)

        data = resp.json()
        return (
            f"Task updated: {data.get('name')} (id: {data.get('id')})\n"
            f"Assignees: {format_assignees(data)}\n"
            f"URL: {data.get('url', 'N/A')}"
        )

    async def clickup_set_task_custom_field(
        self,
        task_id: str,
        field_id: str,
        value: str | int | float | bool | dict | list | None,
    ) -> str:
        """Set or update a single custom field on an existing ClickUp task.

        For drop-down fields, ``value`` must be the option UUID, not the label.
        """
        if self.check_task:
            error = await self.check_task(task_id, field_id)
            if error:
                return error
        resp = await self.request(
            "POST", f"/task/{task_id}/field/{field_id}", json={"value": value}
        )
        if resp.status_code != 200:
            return self.error(resp)
        return f"Custom field {field_id} set on task {task_id}."


async def create_task_core(list_id: str, name: str, **options: Any) -> str:
    return await ClickUpWrites(clickup_request).clickup_create_task(list_id, name, **options)


async def update_task_core(task_id: str, **options: Any) -> str:
    return await ClickUpWrites(clickup_request).clickup_update_task(task_id, **options)


async def set_task_custom_field_core(
    task_id: str,
    field_id: str,
    value: str | int | float | bool | dict | list | None,
) -> str:
    return await ClickUpWrites(clickup_request).clickup_set_task_custom_field(
        task_id, field_id, value
    )
