# /// script
# requires-python = "==3.11.*"
# dependencies = ["onepassword-sdk==0.5.0"]
# ///
"""Service configuration for macOS and Codex Cloud. Never persist or log credentials."""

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

# Private routing settings stay outside this public repository and outside the
# credential store. A settings file cannot supply credentials or select a database.
SETTINGS = {
    "web": set(),
    "api": {
        "SERNIA_TEAM_PHONE",
        "TWILIO_ESCALATION_FROM_NUMBER",
        "SERNIA_TEAM_PHONE_EXTENSION",
        "ESCALATION_IGNORED_SENDERS",
        "ESCALATION_CUSTOM_INSTRUCTIONS",
        "VAPID_CLAIM_EMAIL",
        "SHOWING_PUBLIC_BASE_URL",
        "AGENT_MESSAGING_ENVIRONMENT",
        "AGENT_MESSAGING_ORIGIN",
        "AGENT_MESSAGING_PUBLIC_ORIGIN",
        "AGENT_MESSAGING_OWNER_ID",
    },
    "mcp": {
        "SERNIA_MCP_DEFAULT_USER",
        "QUO_SERNIA_AI_PHONE_ID",
        "QUO_SHARED_EXTERNAL_PHONE_ID",
        "QUO_INTERNAL_COMPANY",
        "CLICKUP_TEAM_ID",
        "INTERNAL_EMAIL_DOMAIN",
    },
}
SECRETS = {
    "web": dev_config.REQUIRED["web"],
    "api": (dev_config.API_KEYS - SETTINGS["api"]) | {"AGENT_MESSAGING_KEY"},
    "mcp": dev_config.MCP_KEYS,
}


# The local integrated listener receives only the development OAuth client
# from the backend reader. Never forward the standalone internal bearer.
MCP_OAUTH_KEYS = {
    name for name in dev_config.MCP_KEYS if name.startswith("FASTMCP_SERVER_AUTH_CLERK_")
}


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


async def read_settings(client: Client, service: str, *, cloud: bool = False) -> dict[str, str]:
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
        raise ConfigError("The Codex Cloud reader must have no vault access.")
    entries = await client.environments.list_secrets(ids[expected], reveal=True)
    allowed = set().union(*(SECRETS[s] for s, env in ENVIRONMENT.items() if env == expected))
    names = {entry.name for entry in entries}
    if len(entries) != len(names) or names - allowed:
        raise ConfigError(
            "Unexpected or duplicate development setting. Check the service allowlist."
        )
    selected = SECRETS[service]
    if embed_mcp(service, cloud):
        selected = selected | MCP_OAUTH_KEYS
        if not MCP_OAUTH_KEYS <= names:
            raise ConfigError("Missing development MCP OAuth settings.")
    values = {e.name: e.value for e in entries if e.name in selected}
    if cloud:
        values.pop("AGENT_MESSAGING_KEY", None)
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

    cloud = dev_config.codex_cloud(dict(os.environ))
    if cloud:
        token = os.environ.pop(dev_config.CLOUD_TOKEN, "")
        if not token.startswith("ops_"):
            raise ConfigError(f"Missing or invalid {dev_config.CLOUD_TOKEN} in Codex Cloud.")
    else:
        token = service_token(ENVIRONMENT[service])
    client = await Client.authenticate(
        auth=token,
        integration_name="Portfolio Codex Cloud" if cloud else "Portfolio local development",
        integration_version="1.0.0",
    )
    return await read_settings(client, service, cloud=cloud)


def routing_settings(raw: str, service: str) -> dict[str, str]:
    try:
        data = json.loads(raw)
        values = data.get(service, {}) if isinstance(data, dict) else None
        if (
            not isinstance(values, dict)
            or values.keys() - SETTINGS[service]
            or not all(isinstance(v, str) and "\0" not in v for v in values.values())
        ):
            raise ValueError
        return values
    except ValueError:
        raise ConfigError(
            "Invalid development routing settings. Check the service allowlist."
        ) from None


def local_settings(primary: Path, service: str) -> dict[str, str]:
    path = primary / ".local/dev-settings.json"
    if not SETTINGS[service] or not path.exists():
        return {}
    if path.is_symlink() or not path.is_file():
        raise ConfigError("Invalid local settings file.")
    try:
        return routing_settings(path.read_text(), service)
    except (ValueError, OSError):
        raise ConfigError("Check the local settings file and service allowlist.") from None


def checkout_settings(service: str, checkout: worktree.Checkout | None) -> dict[str, str]:
    # Cloud has its own checkout and PostgreSQL. Ignore local files, Git state,
    # and generic database variables that may belong to a sibling repository.
    state = {}
    if checkout is None:
        settings = routing_settings(os.getenv(dev_config.CLOUD_SETTINGS, "{}"), service)
        if (
            service == "api"
            and not (SETTINGS["api"] & dev_config.REQUIRED["api"]) <= settings.keys()
        ):
            raise ConfigError(f"Missing API routing settings in {dev_config.CLOUD_SETTINGS}.")
        if any(key.startswith("AGENT_MESSAGING_") for key in settings):
            raise ConfigError("Local agent messaging settings are unavailable in Cloud.")
        url = os.getenv("PORTFOLIO_DATABASE_URL", worktree.LOCAL_URL + "portfolio")
        api_port = os.getenv("PORT", "8100")
    else:
        settings = local_settings(checkout.main, service)
        if checkout.git_dir != checkout.common:
            state = worktree.read_state(checkout)
            if not state:
                raise ConfigError("Provision this worktree before starting the service.")
        url = worktree.LOCAL_URL + state.get("database", "portfolio")
        api_port = str(state.get("api_port", os.getenv("PORT", "8000")))
    if service == "web":
        return {
            "VITE_PORT": str(state.get("web_port", os.getenv("VITE_PORT", "5173"))),
            "BACKEND_PORT": api_port if state else os.getenv("BACKEND_PORT", api_port),
        }
    if service == "mcp":
        root = checkout.root if checkout else dev_config.ROOT
        port = os.getenv("MCP_PORT", str(state["api_port"] + 2000) if state else "8090")
        return {
            **settings,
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
        or dev_config.other_hosted(dict(os.environ))
    ):
        return 2
    try:
        cloud = dev_config.codex_cloud(dict(os.environ))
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
        if service == "api" and not cloud and os.getenv("SERNIA_AI_LOCAL_MCP_TOOLS"):
            env["SERNIA_AI_LOCAL_MCP_TOOLS"] = os.environ["SERNIA_AI_LOCAL_MCP_TOOLS"]
        if embed_mcp(service, cloud):
            assert checkout is not None  # local worktrees only
            # Keep the standalone mailbox, phone lines and ClickUp routing.
            # local_settings applies the same allowlist as the MCP launcher.
            env.update(local_settings(checkout.main, "mcp"))
            env.update({key: values[key] for key in MCP_OAUTH_KEYS})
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
