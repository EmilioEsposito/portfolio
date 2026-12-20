"""Connector adapter for the shared ClickUp task search."""

from __future__ import annotations

from sernia_mcp.core.clickup.reads import _catalog


async def search_tasks_core(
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
    return await _catalog().clickup_search_tasks(
        query=query,
        statuses=statuses,
        assignee_ids=assignee_ids,
        tags=tags,
        list_ids=list_ids,
        space_ids=space_ids,
        include_closed=include_closed,
        due_date_gt=due_date_gt,
        due_date_lt=due_date_lt,
        order_by=order_by,
        subtasks=subtasks,
        page=page,
    )
