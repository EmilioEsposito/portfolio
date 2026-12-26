# /// script
# requires-python = "==3.13.*"
# dependencies = ["onepassword-sdk==0.5.0"]
# ///
"""Service configuration for macOS and cloud sessions. Never persist or log credentials."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if __package__:
    from scripts import dev_config, worktree
else:
    import dev_config
    import worktree

if TYPE_CHECKING:
    from onepassword import Client

# The trusted binding is selected by the command, independently of the token.
WEB = "portfolio-local-web"
BACKEND = "portfolio-local-backend"
ENVIRONMENT = {"web": WEB, "api": BACKEND, "mcp": BACKEND}
KEYCHAIN_ACCOUNT = "1password"

# Only these optional settings belong to a specific Mac. Shared routing is
# read from the backend Environment on both the Mac and in cloud sessions.
LOCAL_API_SETTINGS = {
    "SERNIA_TEAM_PHONE_EXTENSION",
    "ESCALATION_CUSTOM_INSTRUCTIONS",
    "SHOWING_PUBLIC_BASE_URL",
    "AGENT_MESSAGING_ENVIRONMENT",
    "AGENT_MESSAGING_ORIGIN",
    "AGENT_MESSAGING_PUBLIC_ORIGIN",
    "AGENT_MESSAGING_OWNER_ID",
}
SECRETS = {
    "web": dev_config.REQUIRED["web"],
    "api": (dev_config.API_KEYS - LOCAL_API_SETTINGS) | {"AGENT_MESSAGING_KEY"},
    "mcp": dev_config.MCP_KEYS,
}

# Claude's cloud sessions read web pages and issues with an open network, so the launcher gives
# them only keys that reach no real person, message or business record. A new key stays out until
# it is added here.
CLAUDE_KEYS = {
    "CLERK_SECRET_KEY",
    "VITE_CLERK_PUBLISHABLE_KEY",
    "SESSION_SECRET_KEY",
    "PORTFOLIO_OPENROUTER_API_KEY",
    "SHOWING_TOKEN_KEY",
    "TURNSTILE_SECRET_KEY",
    "TURNSTILE_SITE_KEY",
    "FASTMCP_SERVER_AUTH_CLERK_DOMAIN",
    "FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID",
    "FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET",
}
# The API does not start without these. No provider accepts them.
MADE_UP = {
    "GOOGLE_OAUTH_CLIENT_ID": "made-up-google-client-id",
    "GOOGLE_OAUTH_CLIENT_SECRET": "made-up-google-client-secret",
    "CLICKUP_API_KEY": "made-up-clickup-key",
    "TWILIO_ACCOUNT_SID": "made-up-twilio-sid",
    "TWILIO_AUTH_TOKEN": "made-up-twilio-token",
    "SERNIA_TEAM_PHONE": "+14125550100",
    "TWILIO_ESCALATION_FROM_NUMBER": "+14125550199",
}


# The local integrated listener also needs MCP routing and the development
# OAuth client. Never forward the standalone internal bearer.
MCP_OAUTH_KEYS = {
    name for name in dev_config.MCP_KEYS if name.startswith("FASTMCP_SERVER_AUTH_CLERK_")
}
EMBEDDED_MCP_KEYS = MCP_OAUTH_KEYS | dev_config.MCP_ROUTING


def embed_mcp(service: str, cloud: bool) -> bool:
    return service == "api" and not cloud and os.getenv("PORTFOLIO_EMBED_MCP") == "1"


class ConfigError(Exception):
    """Only fixed diagnostics can reach the terminal."""


def service_token(environment: str) -> str:
    if sys.platform != "darwin":
        raise ConfigError("Local 1Password startup requires macOS Keychain.")
    try:
        found = subprocess.run(
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                environment,
                "-a",
                KEYCHAIN_ACCOUNT,
                "-w",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise ConfigError("Local token unavailable. Check the service's Keychain entry.") from None
    token = found.stdout.strip()
    if not token.startswith("ops_"):
        raise ConfigError("Invalid local service account token.")
    return token


async def read_settings(
    client: Client, service: str, *, cloud: bool = False, claude: bool = False
) -> dict[str, str]:
    expected = ENVIRONMENT[service]
    environments = await client.environments.list()
    grants = {WEB, BACKEND} if cloud else {expected}
    ids = {env.name: env.id for env in environments}
    if (
        len(environments) != len(grants)
        or ids.keys() != grants
        or len(set(ids.values())) != len(grants)
    ):
        raise ConfigError("Unexpected 1Password development Environment grants.")
    if cloud and await client.vaults.list():
        raise ConfigError("The cloud reader must have no vault access.")
    entries = await client.environments.list_secrets(ids[expected], reveal=True)
    allowed = set().union(*(SECRETS[s] for s, env in ENVIRONMENT.items() if env == expected))
    names = {entry.name for entry in entries}
    if len(entries) != len(names) or names - allowed:
        raise ConfigError(
            "Unexpected or duplicate development setting. Check the service allowlist."
        )
    selected = SECRETS[service]
    if embed_mcp(service, cloud):
        selected = selected | EMBEDDED_MCP_KEYS
        if not MCP_OAUTH_KEYS <= names:
            raise ConfigError("Missing development MCP OAuth settings.")
    values = {e.name: e.value for e in entries if e.name in selected}
    if cloud:
        values.pop("AGENT_MESSAGING_KEY", None)
    if claude:
        values = {k: v for k, v in values.items() if k in CLAUDE_KEYS}
        if service == "api":
            values.update(MADE_UP)
    if any(not v.strip(" *=\n\t") or "\0" in v for v in values.values()):
        raise ConfigError("An empty or invalid setting was returned.")
    if service in ("api", "web") and not re.fullmatch(
        r"sk_test_[A-Za-z0-9_-]+", values.get("CLERK_SECRET_KEY", "")
    ):
        raise ConfigError("Expected a development Clerk secret key.")
    if service == "web" and not re.fullmatch(
        r"pk_test_[A-Za-z0-9_+-]+={0,2}", values.get("VITE_CLERK_PUBLISHABLE_KEY", "")
    ):
        raise ConfigError("Expected a development Clerk publishable key.")
    if (service == "mcp" or embed_mcp(service, cloud)) and not re.fullmatch(
        r"[a-z0-9.-]+\.clerk\.accounts\.dev", values.get("FASTMCP_SERVER_AUTH_CLERK_DOMAIN", "")
    ):
        raise ConfigError("Expected a development Clerk OAuth domain.")
    return values


async def fetch(service: str) -> dict[str, str]:
    from onepassword import Client

    cloud = dev_config.cloud_session(dict(os.environ))
    if cloud:
        token = os.environ.pop(dev_config.CLOUD_TOKEN, "")
        if not token.startswith("ops_"):
            raise ConfigError(f"Missing or invalid {dev_config.CLOUD_TOKEN} in this cloud session.")
    else:
        token = service_token(ENVIRONMENT[service])
    client = await Client.authenticate(
        auth=token,
        integration_name="Portfolio cloud session" if cloud else "Portfolio local development",
        integration_version="1.0.0",
    )
    claude = dev_config.claude_cloud(dict(os.environ))
    return await read_settings(client, service, cloud=cloud, claude=claude)


def local_api_settings(primary: Path) -> dict[str, str]:
    path = primary / ".local/dev-settings.json"
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file():
        raise ConfigError("Invalid local settings file.")
    try:
        data = json.loads(path.read_text())
        values = data.get("api", {}) if isinstance(data, dict) else None
        if (
            not isinstance(values, dict)
            or values.keys() - LOCAL_API_SETTINGS - dev_config.API_ROUTING
        ):
            raise ValueError
        # An older checkout can leave stale routes here. Never use them as
        # overrides or as a fallback when a required 1Password value is absent.
        local = {k: v for k, v in values.items() if k in LOCAL_API_SETTINGS}
        if not all(isinstance(v, str) and "\0" not in v for v in local.values()):
            raise ValueError
        return local
    except (ValueError, OSError):
        raise ConfigError("Check the local settings file and service allowlist.") from None


def checkout_settings(service: str, checkout: worktree.Checkout | None) -> dict[str, str]:
    # Cloud has its own checkout and PostgreSQL. Ignore local files, Git state,
    # and generic database variables that may belong to a sibling repository.
    settings = {}
    state = {}
    if checkout is None:
        url = os.getenv("PORTFOLIO_DATABASE_URL", worktree.LOCAL_URL + "portfolio")
        api_port = os.getenv("PORT", "8100")
    else:
        if service == "api":
            settings = local_api_settings(checkout.main)
        try:
            state = worktree.linked_settings(checkout)
        except worktree.WorktreeError as exc:
            raise ConfigError(str(exc)) from None
        if state and service != "mcp":
            return {**settings, **worktree.routing(service, state)}
        url = worktree.LOCAL_URL + "portfolio"
        api_port = os.getenv("PORT", "8000")
    if service == "web":
        return {
            "VITE_PORT": os.getenv("VITE_PORT", "5173"),
            "BACKEND_PORT": os.getenv("BACKEND_PORT", api_port),
        }
    if service == "mcp":
        root = checkout.root if checkout else dev_config.ROOT
        port = os.getenv("MCP_PORT", str(state["api_port"] + 2000) if state else "8090")
        return {
            "PORT": port,
            "SERNIA_MCP_BASE_URL": f"http://localhost:{port}",
            "SERNIA_MCP_WORKSPACE_PATH": str(root / ".local/mcp-workspace"),
        }
    return {
        **settings,
        "PORT": api_port,
        "DATABASE_URL": url,
        "DATABASE_URL_UNPOOLED": url,
        "DATABASE_REQUIRE_SSL": "false",
        "BACKGROUND_AUTOMATION_ENABLED": "false",
    }


def main() -> int:
    if len(sys.argv) < 3:
        return 2
    service, action, *python_args = sys.argv[1:]
    if (
        service not in ENVIRONMENT
        or action not in ("check", "start", "migrate", "python")
        or (action in ("migrate", "python") and service != "api")
        or (action == "python") != bool(python_args)
        or dev_config.deployed(dict(os.environ))
    ):
        return 2
    try:
        cloud = dev_config.cloud_session(dict(os.environ))
        checkout = None if cloud else worktree.Checkout.find(dev_config.ROOT)
        local = checkout_settings(service, checkout)
        host = {k: v for k, v in os.environ.items() if k in dev_config.BASELINE}
        values = asyncio.run(asyncio.wait_for(fetch(service), 20))
        if service == "mcp":
            env = {
                **host,
                **local,
                **values,
                "PORTFOLIO_CONFIG_SOURCE": "1password",
                "PYTHON_DOTENV_DISABLED": "1",
                "LOGFIRE_SEND_TO_LOGFIRE": "false",
            }
        else:
            env = dev_config.environment(service, {**values, **local}, host, "1password")
        if service == "api" and dev_config.claude_cloud(dict(os.environ)):
            names = ", ".join(sorted(MADE_UP))
            print(f"api: made up in Claude cloud sessions: {names}", flush=True)
        if service == "api" and not cloud and os.getenv("SERNIA_AI_LOCAL_MCP_TOOLS"):
            env["SERNIA_AI_LOCAL_MCP_TOOLS"] = os.environ["SERNIA_AI_LOCAL_MCP_TOOLS"]
        if embed_mcp(service, cloud):
            env.update({k: v for k, v in values.items() if k in EMBEDDED_MCP_KEYS})
            env.update(
                SERNIA_MCP_HOSTNAME="localhost",
                SERNIA_MCP_BASE_URL=f"http://localhost:{env['PORT']}",
                SERNIA_MCP_CLERK_OAUTH_CLIENT_ID=values["FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID"],
            )
        return dev_config.launch(service, action, env, values, *python_args)
    except (ConfigError, dev_config.ConfigError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        print(
            "Development startup failed. Check dependencies, 1Password access and connectivity.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
