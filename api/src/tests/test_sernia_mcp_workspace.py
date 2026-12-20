"""The API's Sernia agent and MCP share a checkout and serialize operations on it."""

import asyncio
import os
from itertools import groupby
from pathlib import Path

import pytest
from sernia_mcp.clients import git_sync as mcp

from api.src.sernia_ai.memory import git_sync as agent

pytestmark = pytest.mark.asyncio


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    # Only local Git repositories are reachable, even if a test forgets its fake remote.
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GITHUB_EMILIO_PERSONAL_WRITE_PAT", "fixture")
    for role in ("AUTHOR", "COMMITTER"):
        for field in ("NAME", "EMAIL"):
            monkeypatch.delenv(f"GIT_{role}_{field}", raising=False)
    remote = tmp_path / "origin.git"
    monkeypatch.setattr(mcp, "_remote_url", lambda _pat: str(remote))
    return tmp_path / "workspace", remote


async def _git(cwd: Path, *args: str) -> str:
    status, text, error = await mcp._run_git(*args, cwd=cwd)
    assert status == 0, error
    return text.strip()


async def test_agent_and_mcp_commit_with_their_own_identity_in_one_checkout(workspace):
    local, remote = workspace
    await _git(remote.parent, "init", "--bare", "-b", "main", str(remote))
    await agent.ensure_repo(local)
    memory = local / "MEMORY.md"
    memory.write_text("Seed")
    await _git(local, "add", "MEMORY.md")
    await _git(local, "commit", "-m", "seed")
    await _git(local, "push", "origin", "main")

    memory.write_text("Agent edit")
    await agent.commit_and_push(local)
    memory.write_text("MCP edit")
    await mcp.commit_and_push(local)
    memory.write_text("Uncommitted edit")
    await agent.pull_workspace(local)
    await mcp.commit_and_push(local)

    assert (await _git(remote, "log", "--reverse", "--format=%an|%cn|%s")).splitlines() == [
        "Sernia AI Agent|Sernia AI Agent|seed",
        "Sernia AI Agent|Sernia AI Agent|agent: update MEMORY.md",
        "Sernia MCP|Sernia MCP|mcp: update MEMORY.md",
        "Sernia AI Agent|Sernia AI Agent|agent: pre-pull commit (local edits preserved)",
    ]
    assert await _git(remote, "show", "main:MEMORY.md") == "Uncommitted edit"


async def test_git_commands_from_concurrent_agent_and_mcp_syncs_do_not_interleave(
    workspace, monkeypatch
):
    local, _ = workspace
    (local / ".git").mkdir(parents=True)
    commands = []

    async def record(*args, **kwargs):
        commands.append(asyncio.current_task().get_name())
        # Yield between commands as the Git subprocess does.
        await asyncio.sleep(0)
        return 0, "", ""

    monkeypatch.setattr(mcp, "_run_git", record)
    syncs = {
        "agent-start": agent.ensure_repo,
        "agent-push": agent.commit_and_push,
        "mcp-pull": mcp.pull_workspace,
        "mcp-push": mcp.commit_and_push,
        "agent-pull": agent.pull_workspace,
    }
    await asyncio.gather(*(asyncio.create_task(fn(local), name=k) for k, fn in syncs.items()))
    # Each sync is one contiguous group of commands, independent of scheduling order.
    assert sorted(name for name, _ in groupby(commands)) == sorted(syncs)
