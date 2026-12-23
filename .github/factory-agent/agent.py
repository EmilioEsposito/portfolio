#!/usr/bin/env python3
"""Give one task to a Claude agent, and open its change as a pull request for a person.

  work   runs the agent in Anthropic's cloud and saves the change it hands over
  open   checks that change and opens the pull request as the factory's bot

The agent has no credentials, and neither command runs anything it wrote. README.md beside
this file has the picture, and instructions.md is what the agent is told.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.with_name("dependency-factory")))
import factory  # the lockfile checks and GitHub helpers that both lanes use

MAX_DOLLARS = 5  # for one task. The Console workspace also has a monthly limit.
MAX_MINUTES = 120
OUTPUTS = {"change.patch", "summary.md"}  # what instructions.md asks the agent to hand over

AGENT = {
    "name": "software-factory",
    "model": {"id": "claude-opus-5-6", "effort": "medium"},
    "system": (HERE / "instructions.md").read_text(),
    "tools": [
        {
            "type": "agent_toolset_20260401",
            "default_config": {"enabled": False},  # so no web search and no web fetch
            "configs": [
                {"name": name, "enabled": True, "permission_policy": {"type": policy}}
                for name, policy in (
                    ("read", "always_allow"),
                    ("glob", "always_allow"),
                    ("grep", "always_allow"),
                    ("write", "auto"),  # Anthropic checks each call and can refuse it
                    ("edit", "auto"),
                    ("bash", "auto"),
                )
            ],
        }
    ],
}
ENVIRONMENT = {
    "name": "software-factory",
    "config": {
        "type": "cloud",
        "networking": {
            "type": "limited",
            "allowed_hosts": [
                "registry.npmjs.org",
                "pypi.org",
                "files.pythonhosted.org",
                # The API reads this file when it starts, so the backend tests need it.
                "openphone-public-api-prod.s3.us-west-2.amazonaws.com",
            ],
        },
    },
}

# These steer CI, other coding agents or Git, so a small edit can matter more than it looks. A
# .gitattributes file, for example, can keep other files out of the diff.
STEERING = set(
    ".github .claude .codex .agents .vscode .mcp.json agents.md claude.md "
    ".gitattributes .gitmodules".split()
)
# Characters that a page does not show, so two names can look the same. Many emoji end with
# U+FE0F, so that one is fine after anything that is not plain ASCII.
HIDDEN = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f"
    "\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ufe00-\ufe0e\ufeff\uffa0\ufff0-\ufffb"
    "\udc80-\udcff\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
    "|(?<![^\x00-\x7f])\ufe0f"
)


# --- Work: run the agent -----------------------------------------------------


def sign_in():
    """Prove to Anthropic which GitHub workflow this is, so no API key is stored anywhere."""
    from anthropic import Anthropic
    from anthropic.lib.credentials import WorkloadIdentityCredentials

    def github_identity() -> str:
        url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=https://api.anthropic.com"
        token = os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)["value"]

    credentials = WorkloadIdentityCredentials(
        identity_token_provider=github_identity,  # called again when the access token runs out
        federation_rule_id=os.environ["ANTHROPIC_FEDERATION_RULE_ID"],
        organization_id=os.environ["ANTHROPIC_ORGANIZATION_ID"],
        service_account_id=os.environ["ANTHROPIC_SERVICE_ACCOUNT_ID"],
        workspace_id=os.environ["ANTHROPIC_WORKSPACE_ID"],
    )
    return Anthropic(credentials=credentials, max_retries=8)


def sync(resource, definition: dict):
    """Make Anthropic's copy match this file. The first run creates it."""
    for item in resource.list():
        if item.name == definition["name"]:
            return resource.update(item.id, **definition)
    return resource.create(**definition)


def wait(client, session_id: str) -> str:
    """Wait until the agent stops, and return why it did."""
    events = client.beta.sessions.events
    stops = ["session.status_idle", "session.status_terminated"]
    deadline, answered = time.monotonic() + MAX_MINUTES * 60, None
    while time.monotonic() < deadline:
        time.sleep(20)
        last = next(iter(events.list(session_id, types=stops, order="desc", limit=1)), None)
        if last is None or last.id == answered:
            continue
        if last.type == "session.status_terminated":
            return "terminated"
        if last.stop_reason.type != "requires_action":
            return last.stop_reason.type
        # The agent asks before a call that Anthropic could not judge. Nobody is here to say yes.
        no = {"type": "user.tool_confirmation", "result": "deny"}
        no["deny_message"] = "Nobody can approve this. Find another way, or say what is missing."
        events.send(
            session_id, events=[{**no, "tool_use_id": i} for i in last.stop_reason.event_ids]
        )
        answered = last.id
    events.send(session_id, events=[{"type": "user.interrupt"}])
    return "time ran out"


def save_outputs(client, session_id: str, folder: Path) -> None:
    """Save the files the agent handed over. They can arrive a few seconds after it stops."""
    for _ in range(6):
        time.sleep(5)
        listed = client.beta.files.list(scope_id=session_id, betas=["managed-agents-2026-04-01"])
        # The newest version of a file comes last, so it wins.
        files = {f.filename: f.id for f in sorted(listed, key=lambda f: f.created_at)}
        if files.keys() >= OUTPUTS:
            break
    for name in OUTPUTS & files.keys():
        client.beta.files.download(files[name]).write_to_file(folder / name)


def work(repo: str, title: str, task: str, folder: Path) -> None:
    client = sign_in()
    session = client.beta.sessions.create(
        agent=sync(client.beta.agents, AGENT).id,
        environment_id=sync(client.beta.environments, ENVIRONMENT).id,
        title=title,
        # The repository is public, so the container clones it without a token and cannot push.
        resources=[
            {
                "type": "github_repository",
                "url": f"https://github.com/{repo}",
                "checkout": {"type": "commit", "sha": factory.run("git", "rev-parse", "HEAD")},
            }
        ],
        budget={
            "type": "limit",
            "max_list_cost": {"amount": str(MAX_DOLLARS * 100), "currency": "USD"},
        },
        initial_events=[
            {
                "type": "user.message",
                "content": [{"type": "text", "text": f"# {title}\n\n{task}"}],
            }
        ],
    )
    console = f"https://platform.claude.com/workspaces/{os.environ['ANTHROPIC_WORKSPACE_ID']}"
    factory.report(f"The agent is working: {console}/agents/sessions/{session.id}")
    stopped = wait(client, session.id)
    save_outputs(client, session.id, folder)
    cost = client.beta.sessions.retrieve(session.id).usage.list_cost
    spent = f"${float(cost.amount) / 100:.2f}" if cost else "an unknown amount"
    factory.report(f"It stopped (`{stopped}`) and cost {spent}.")


# --- Open: check the change and open the pull request ------------------------


def check_change(patch: Path) -> list[str]:
    """Refuse what a person cannot see in the staged change, and check the lockfiles for them.

    Return a line for each package that changes in a lockfile. The checks show that its releases
    are real, but not that we need them.
    """
    found, moves = [], {}
    for line in patch.read_bytes().decode(errors="surrogateescape").split("\n"):
        if line == "GIT binary patch":
            found.append("it has a binary file")
        elif line.startswith("+") and (hidden := HIDDEN.search(line)):
            found.append(f"it adds a hidden character: {ascii(line[: hidden.end()][-60:])}")
    # Git prints each file as ":<old mode> <new mode> ...", then its path.
    every = ("--no-renames", "--ignore-submodules=none")
    staged = factory.run("git", "diff", "--cached", "--raw", "-z", *every).split("\0")
    for entry, path in zip(staged[::2], staged[1::2], strict=False):
        if HIDDEN.search(path):
            found.append(f"{ascii(path)} has a hidden character in its name")
        if entry.split()[1] not in ("100644", "100755", "000000"):  # 000000 is a deleted file
            found.append(f"{path} is a link, not a file")
        if not STEERING.isdisjoint(path.lower().split("/")):
            found.append(f"{path} steers CI, agents or Git, so a person has to change it")
    for path in factory.LOCKS:
        old, new = (factory.run("git", "show", f"{at}:{path}") + "\n" for at in ("HEAD", ""))
        if old == new:
            continue
        check = factory.check_npm if path == factory.NPM_LOCK else factory.check_uv
        found += factory.too_new(check(old, new, routine=False), factory.MIN_AGE_DAYS)
        locked = [sorted(factory.locked(path, text)) for text in (old, new)]
        for package in sorted({name for name, _ in {*locked[0]} ^ {*locked[1]}}):
            was, now = (", ".join(v for name, v in known if name == package) for known in locked)
            moves[f"{package} {was or 'new'} → {now or 'removed'}"] = None
    if found:
        raise factory.FactoryError("; ".join(found[:10]))
    return list(moves)


def open_pull(repo: str, title: str, folder: Path, run_id: str, attempt: str) -> str:
    summary, patch = folder / "summary.md", folder / "change.patch"
    if not summary.exists():
        raise factory.FactoryError("the agent did not finish")
    # An invisible character after each @, so that GitHub notifies nobody the agent names.
    text = summary.read_text()[:20_000].replace("@", "@\u200b")
    if not patch.exists():
        raise factory.FactoryError(f"the agent made no change: {text}")

    # Only into Git's index, so nothing the agent wrote is on disk where it could run.
    factory.run("git", "apply", "--cached", str(patch.resolve()))
    moves = "\n".join(check_change(patch)).replace("`", "'") or "nothing"
    github = f"{os.environ['GITHUB_SERVER_URL']}/{repo}"
    run, guide = f"{github}/actions/runs/{run_id}", f"{github}/tree/main/.github/factory-agent"
    factory.run("git", "commit", "-m", title, "-m", run)
    branch = f"factory-agent/{run_id}-{attempt}"
    factory.run("git", "push", "origin", f"HEAD:refs/heads/{branch}")
    # Our part comes first, so that nothing in the agent's text can hide it.
    body = (
        "An AI agent wrote this change and the text below the line, so read both before you merge. "
        f"[Run]({run}), [how this works]({guide}).\n\nWhat changes in the lockfiles:\n\n"
        f"```text\n{moves}\n```\n\n---\n\n{text}"
    )
    to_main = ("--repo", repo, "--base", "main", "--head", branch)
    pull = factory.as_app("gh", "pr", "create", *to_main, "--title", title, "--body", body)
    reviewers = f"repos/{repo}/pulls/{pull.rsplit('/', 1)[1]}/requested_reviewers"
    factory.as_app("gh", "api", reviewers, "-f", f"reviewers[]={repo.split('/')[0]}")
    return pull


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["work", "open"])
    parser.add_argument("--folder", type=Path, required=True, help="where the change is kept")
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    repo, title = os.environ["GITHUB_REPOSITORY"], os.environ["TITLE"]
    if args.command == "work":
        work(repo, title, os.environ["TASK"], args.folder)
        return 0

    run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    try:
        factory.report(f"Opened {open_pull(repo, title, args.folder, run_id, attempt)}")
    except Exception as error:  # Nobody watches these runs, so any failure must be reported.
        reason = " ".join(str(error).split()) or type(error).__name__
        factory.report(f"**Stopped:** {reason}")
        factory.ask_for_help(repo, f"{title}: {reason}", run_id)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
