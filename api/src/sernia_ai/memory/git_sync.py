"""Use the MCP workspace sync and its process lock with Sernia AI's commit identity."""

from pathlib import Path

from sernia_mcp.clients import git_sync

_AGENT = git_sync.WorkspaceAuthor("Sernia AI Agent", "agent")


async def ensure_repo(workspace_path: Path) -> None:
    await git_sync.ensure_repo(workspace_path, author=_AGENT)


async def pull_workspace(workspace_path: Path) -> None:
    await git_sync.pull_workspace(workspace_path, author=_AGENT)


async def commit_and_push(workspace_path: Path) -> None:
    await git_sync.commit_and_push(workspace_path, author=_AGENT)
