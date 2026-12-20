# /// script
# requires-python = "==3.11.*"
# dependencies = ["onepassword-sdk==0.5.0"]
# ///
"""Opt-in local web launcher. Never serialize credentials or print provider errors."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from onepassword import Client

ENVIRONMENT = "portfolio-local-web"
KEYCHAIN_SERVICE = ENVIRONMENT
KEYCHAIN_ACCOUNT = "1password"


class PilotError(Exception):
    """Only fixed diagnostics can reach the terminal."""


def service_token() -> str:
    if sys.platform != "darwin":
        raise PilotError("The local web pilot requires macOS Keychain.")
    try:
        found = subprocess.run(
            [
                "/usr/bin/security",
                "find-generic-password",
                "-s",
                KEYCHAIN_SERVICE,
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
        raise PilotError("Local web token unavailable. Check the pilot Keychain entry.") from None
    token = found.stdout.strip()
    if not token.startswith("ops_"):
        raise PilotError("Invalid local web service account token.")
    return token


async def read_pair(client: Client) -> dict[str, str]:
    environments = await client.environments.list()
    if len(environments) != 1 or environments[0].name != ENVIRONMENT:
        raise PilotError("Expected access to exactly the local web Environment.")
    entries = await client.environments.list_secrets(environments[0].id, reveal=True)
    values = {entry.name: entry.value for entry in entries}
    if len(entries) != 2 or set(values) != {"CLERK_SECRET_KEY", "VITE_CLERK_PUBLISHABLE_KEY"}:
        raise PilotError("Unexpected local web key set. Check the two required Clerk keys.")
    if not re.fullmatch(r"sk_test_[A-Za-z0-9_-]+", values["CLERK_SECRET_KEY"]) or not re.fullmatch(
        r"pk_test_[A-Za-z0-9_+-]+={0,2}", values["VITE_CLERK_PUBLISHABLE_KEY"]
    ):
        raise PilotError("Only development Clerk keys are permitted.")
    return values


async def fetch() -> dict[str, str]:
    from onepassword import Client

    client = await Client.authenticate(
        auth=service_token(), integration_name="Portfolio local web", integration_version="1.0.0"
    )
    return await read_pair(client)


def main() -> int:
    # Script entry point. Use the regular launcher for allowlists, redaction and signals.
    import dev_config
    import worktree

    if sys.argv[1:] not in (["check"], ["start"]):
        return 2
    try:
        checkout = worktree.Checkout.find(dev_config.ROOT)
        host = {k: v for k, v in os.environ.items() if k in dev_config.BASELINE}
        if checkout.git_dir == checkout.common:
            host.update(
                {k: os.environ[k] for k in ("VITE_PORT", "BACKEND_PORT") if k in os.environ}
            )
        else:
            state = worktree.read_state(checkout)
            if not state:
                raise PilotError("Provision this worktree before starting the web pilot.")
            host.update(VITE_PORT=str(state["web_port"]), BACKEND_PORT=str(state["api_port"]))
        values = asyncio.run(asyncio.wait_for(fetch(), 20))
        env = dev_config.environment("web", values, host, "1password")
        return dev_config.launch("web", sys.argv[1], env, values)
    except (PilotError, dev_config.ConfigError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        print(
            "Local web pilot failed. Check worktree setup, 1Password access and connectivity.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
