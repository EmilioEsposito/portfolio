"""The two AI agents: what each one is, where it runs, and who it is on GitHub.

Both are Claude Managed Agents. Anthropic runs the model and gives each session a container of its
own. Neither the model nor the code in that container is given a GitHub token. Anthropic keeps the
tokens outside and adds them to what leaves: one to `git push`, one to the calls of GitHub's tools.
"""

from __future__ import annotations

import json
import math
import os
import time
import urllib.request
from pathlib import Path

import factory  # the GitHub helpers that both lanes use

MAX_MINUTES = 50  # for one message to an agent, because its GitHub tokens last an hour
GITHUB_TOOLS = {"type": "url", "name": "github", "url": "https://api.githubcopilot.com/mcp/"}


def allow(policy: str, *names: str) -> list[dict]:
    return [
        {"name": name, "enabled": True, "permission_policy": {"type": policy}} for name in names
    ]


def definition(name: str, prompt: str, *on_github: str) -> dict:
    """An agent as Anthropic stores it. The two differ in their prompt and their GitHub tools."""
    return {
        "name": name,
        "model": {"id": "claude-opus-5-6", "effort": "medium"},
        "system": Path(__file__).with_name("prompts").joinpath(prompt).read_text(),
        "mcp_servers": [GITHUB_TOOLS],
        "tools": [
            {
                "type": "agent_toolset_20260401",
                "default_config": {"enabled": False},  # so no web search and no web fetch
                "configs": [
                    # Not "read", which also takes the AGENTS.md beside a file as instructions, even
                    # in a package that a stranger wrote.
                    *allow("always_allow", "glob", "grep"),
                    # Anthropic checks each of these calls and can refuse it.
                    *allow("auto", "write", "edit", "bash"),
                ],
            },
            {
                "type": "mcp_toolset",
                "mcp_server_name": GITHUB_TOOLS["name"],
                "default_config": {"enabled": False},
                "configs": allow("auto", *on_github),
            },
        ],
    }


AGENTS = {
    "worker": definition(
        "software-factory",
        "worker.md",
        "create_pull_request",
        "add_reply_to_pull_request_comment",
    ),
    "reviewer": definition(
        "software-factory-reviewer",
        "reviewer.md",
        "pull_request_review_write",
        "add_comment_to_pending_review",
    ),
}
ENVIRONMENT = {
    "name": "software-factory",
    "config": {
        "type": "cloud",
        "networking": {
            "type": "limited",  # to these hosts, the repository and GitHub's tools
            "allow_mcp_servers": True,
            "allowed_hosts": [
                "registry.npmjs.org",
                "pypi.org",
                "files.pythonhosted.org",
                # The container has older versions of Node and Python than the repository needs.
                "nodejs.org",
                "releases.astral.sh",  # uv gets Python here
            ],
        },
    },
}


class Bot:
    """One of our two GitHub Apps. Its key stays here, and only tokens that last an hour leave."""

    def __init__(self, repo: str, client_id: str, key: str):
        self.repo, self.client_id, self.key = repo, client_id, key
        installation = self.ask(f"repos/{repo}/installation")
        self.name = f"{installation['app_slug']}[bot]"
        self.tokens = f"app/installations/{installation['id']}/access_tokens"

    def token(self, **permissions: str) -> str:
        """A token for this repository, with these permissions or else with all that the App has."""
        body = {"repositories": [self.repo.split("/")[1]]}
        if permissions:
            body["permissions"] = permissions
        token = self.ask(self.tokens, body)["token"]
        print(f"::add-mask::{token}", flush=True)  # so that no log can show it
        return token

    def ask(self, path: str, body: dict | None = None) -> dict:
        import jwt

        def answer():
            now = int(time.time())
            proof = {"iss": self.client_id, "iat": now - 60, "exp": now + 540}
            request = urllib.request.Request(
                f"https://api.github.com/{path}",
                data=json.dumps(body).encode() if body else None,
                headers={"Authorization": f"Bearer {jwt.encode(proof, self.key, 'RS256')}"},
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return json.load(response)
            except OSError as error:
                raise factory.FactoryError(f"GitHub gave the bot no token: {error}") from error

        return factory.wait_for(answer, minutes=2)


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


def message(text: str) -> dict:
    return {"type": "user.message", "content": [{"type": "text", "text": text}]}


def budget(cents: int) -> dict:
    return {"type": "limit", "max_list_cost": {"amount": str(cents), "currency": "USD"}}


class Agent:
    """The worker or a reviewer, at work in its container."""

    def __init__(self, client, kind: str, bot: Bot, commit: str, title: str, text: str, cents: int):
        self.client, self.kind, self.bot, self.last_stop = client, kind, bot, None
        for_git, for_tools = self.new_tokens()
        self.vault = client.beta.vaults.create(display_name=title[:200]).id
        access = {"type": "static_bearer", "mcp_server_url": GITHUB_TOOLS["url"]}
        self.credential = client.beta.vaults.credentials.create(
            vault_id=self.vault, auth={**access, "token": for_tools}
        ).id
        repository = {
            "type": "github_repository",
            "url": f"https://github.com/{bot.repo}",
            "checkout": {"type": "commit", "sha": commit},
        }
        if for_git:
            repository["authorization_token"] = for_git
        self.id = client.beta.sessions.create(
            agent=sync(client.beta.agents, AGENTS[kind]).id,
            environment_id=sync(client.beta.environments, ENVIRONMENT).id,
            title=title,
            resources=[repository],
            vault_ids=[self.vault],
            budget=budget(cents),
            initial_events=[message(text)],
        ).id
        workspace = f"workspaces/{os.environ['ANTHROPIC_WORKSPACE_ID']}"
        link = f"https://platform.claude.com/{workspace}/agents/sessions/{self.id}"
        factory.report(f"The {kind} is at work: {link}")

    def new_tokens(self) -> tuple[str | None, str]:
        """One for `git push` and one for GitHub's tools."""
        if self.kind == "worker":
            return self.bot.token(contents="write"), self.bot.token(pull_requests="write")
        # The reviewer cannot push. Its other token has every permission of its App, because GitHub
        # counts an approval only from a bot that is allowed to write.
        return None, self.bot.token()

    def wake(self, text: str, cents: int) -> str:
        """Continue the worker's session. Its old tokens may have run out, so it gets new ones."""
        sessions, credentials = self.client.beta.sessions, self.client.beta.vaults.credentials
        for_git, for_tools = self.new_tokens()
        (repository,) = sessions.resources.list(self.id)
        sessions.resources.update(repository.id, session_id=self.id, authorization_token=for_git)
        access = {"type": "static_bearer", "token": for_tools}
        credentials.update(self.credential, vault_id=self.vault, auth=access)
        sessions.update(self.id, budget=budget(cents))
        sessions.events.send(self.id, events=[message(text)])
        return self.finish()

    def finish(self) -> str:
        """Wait until the agent stops, and return why it did."""
        stopped = self.wait()
        factory.report(f"The {self.kind} stopped: {stopped}. Cost: ${self.cents() / 100:.2f}")
        return stopped

    def wait(self) -> str:
        events = self.client.beta.sessions.events
        stops = ["session.status_idle", "session.status_terminated"]
        deadline = time.monotonic() + MAX_MINUTES * 60
        while time.monotonic() < deadline:
            time.sleep(20)
            last = next(iter(events.list(self.id, types=stops, order="desc", limit=1)), None)
            if last is None or last.id == self.last_stop:
                continue
            self.last_stop = last.id
            if last.type == "session.status_terminated":
                return "terminated"
            if last.stop_reason.type != "requires_action":
                return last.stop_reason.type
            # The agent asks before a call that Anthropic could not judge. Nobody can say yes here.
            no = {"type": "user.tool_confirmation", "result": "deny"}
            no["deny_message"] = (
                "Nobody can approve this. Find another way, or say what is missing."
            )
            answers = [{**no, "tool_use_id": call} for call in last.stop_reason.event_ids]
            events.send(self.id, events=answers)
        events.send(self.id, events=[{"type": "user.interrupt"}])
        return "time ran out"

    def cents(self) -> int:
        cost = self.client.beta.sessions.retrieve(self.id).usage.list_cost
        return math.ceil(float(cost.amount)) if cost else 0

    def last_message(self) -> str:
        events = self.client.beta.sessions.events
        said = events.list(self.id, types=["agent.message"], order="desc", limit=1)
        last = next(iter(said), None)
        return " ".join(part.text for part in last.content) if last else ""

    def last_words(self) -> str:
        """The start of the agent's last message, for when it did not do its part."""
        return " ".join(self.last_message().split())[:500] or "it said nothing"

    def close(self) -> None:
        """Delete Anthropic's copy of the token for GitHub's tools."""
        self.client.beta.vaults.delete(self.vault)
