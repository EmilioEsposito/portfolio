"""Route a dedicated hostname to the private MCP listener before the API stack."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# Only the direct HTTP Host selects the listener. Railway and web proxies
# may also supply forwarding headers, which do not establish this boundary.
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DNS_NAME = re.compile(rf"{_DNS_LABEL}(?:\.{_DNS_LABEL})*")
_AUTH = "FASTMCP_SERVER_AUTH_CLERK_"


def configured_hostname(env: Mapping[str, str]) -> str | None:
    """Validate the explicitly enabled host without reflecting inbound URL data."""
    if "SERNIA_MCP_HOSTNAME" not in env:
        return None
    host = env["SERNIA_MCP_HOSTNAME"].strip().lower()
    if len(host) > 253 or not _DNS_NAME.fullmatch(host):
        raise RuntimeError("Set SERNIA_MCP_HOSTNAME to a single DNS hostname without a port")
    origin = env.get("SERNIA_MCP_BASE_URL", "")
    if host == "localhost":
        if (
            any(k.startswith("RAILWAY_") for k in env)
            or not re.fullmatch(r"http://localhost:[1-9][0-9]{0,4}", origin)
            or int(origin.rsplit(":", 1)[-1]) > 65535
        ):
            raise RuntimeError("Only local development may use an HTTP localhost MCP origin")
    elif origin != "https://" + host:
        raise RuntimeError("SERNIA_MCP_BASE_URL must be the exact HTTPS origin of the MCP host")
    if env.get("SERNIA_MCP_DISABLE_AUTH", "").strip().lower() not in (
        "",
        "0",
        "no",
        "false",
    ) or env.get("SERNIA_MCP_INTERNAL_BEARER_TOKEN"):
        raise RuntimeError("The integrated MCP requires Clerk OAuth only")
    if not all(
        env.get(_AUTH + name, "").strip() for name in ("DOMAIN", "CLIENT_ID", "CLIENT_SECRET")
    ):
        raise RuntimeError("Incomplete integrated MCP Clerk configuration")
    if env[_AUTH + "CLIENT_ID"] != env.get("SERNIA_MCP_CLERK_OAUTH_CLIENT_ID"):
        raise RuntimeError("MCP OAuth client must match the API's allowed MCP client")
    if (
        env.get("SERNIA_MCP_ALLOWED_EMAIL_DOMAINS", "serniacapital.com").strip().lower()
        != "serniacapital.com"
        or env.get("INTERNAL_EMAIL_DOMAIN", "serniacapital.com").strip().lower()
        != "serniacapital.com"
    ):
        raise RuntimeError("The integrated MCP requires the Sernia Capital email domain")
    production = env.get("RAILWAY_ENVIRONMENT_NAME", "").strip().lower() == "production"
    if production:
        if host != "mcp.serniacapital.com" or env[_AUTH + "DOMAIN"] != "clerk.serniacapital.com":
            raise RuntimeError("Production requires the canonical MCP and Clerk domains")
    elif host in {
        "mcp.serniacapital.com",
        "mcp.sernia.ai",
        "sernia-fastmcp-production.up.railway.app",
    } or not re.fullmatch(r"[a-z0-9.-]+\.clerk\.accounts\.dev", env[_AUTH + "DOMAIN"]):
        raise RuntimeError("Non-production MCP requires a separate host and development Clerk")
    return host


def _host(scope: Scope) -> str | None:
    headers = [v for k, v in scope["headers"] if k.lower() == b"host"]
    if len(headers) != 1:
        return None
    host = headers[0].decode("latin-1").lower()
    # Also accept IPv6 loopback on the API's local listener.
    if host.startswith("["):
        try:
            parsed = urlsplit("//" + host)
            if parsed.hostname == "::1" and host in ("[::1]", f"[::1]:{parsed.port}"):
                return "::1"
        except ValueError:
            pass
        return None
    hostname, separator, port = host.partition(":")
    if separator and (not re.fullmatch("[0-9]{1,5}", port) or not 0 < int(port) <= 65535):
        return None
    hostname = hostname.removesuffix(".")
    return hostname if _DNS_NAME.fullmatch(hostname) else None


class McpHostDispatch:
    """Run MCP outside FastAPI tracing, sessions and CORS."""

    def __init__(self, app: ASGIApp, *, mcp_app: ASGIApp, hostname: str):
        self.app = app
        self.mcp_app = mcp_app
        self.hostname = hostname

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            host = _host(scope)
            if host is None:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await PlainTextResponse("Bad Request", status_code=400)(scope, receive, send)
                return
            if host == self.hostname:
                await self.mcp_app(scope, receive, send)
                return
        await self.app(scope, receive, send)


def mount(api: FastAPI, mcp_app: Starlette, hostname: str) -> McpHostDispatch:
    """Nest the MCP session manager inside the API's existing lifespan."""
    original = api.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[Mapping[str, object] | None]:
        async with original(app) as state, mcp_app.router.lifespan_context(mcp_app):
            yield state

    api.router.lifespan_context = lifespan
    return McpHostDispatch(api, mcp_app=mcp_app, hostname=hostname)


def with_mcp_host(api: FastAPI, workspace: Path) -> ASGIApp:
    """Install all integrations before importing the decorated tool catalog."""
    host = configured_hostname(os.environ)
    if host is None:
        return api
    if "sernia_mcp.server" in sys.modules:
        raise RuntimeError("The embedded MCP host must own server initialization")

    from sernia_mcp import config, persistence

    from api.src.sernia_mcp_host.operations import install_operations
    from api.src.sernia_mcp_host.storage import ApprovalStore, PostgresClerkProvider

    # The API initializes its workspace once. All tool bindings are immutable
    # for the lifetime of this worker, independent of which caller is active.
    config.WORKSPACE_PATH = workspace.resolve()
    persistence.clerk_provider = PostgresClerkProvider
    persistence.approval_store = ApprovalStore(
        base_url=config.SERNIA_MCP_BASE_URL,
        client_secret=os.environ[_AUTH + "CLIENT_SECRET"],
    )
    from api.src.sernia_ai.knowledge import database_knowledge

    if database_knowledge():
        from sernia_mcp.core import knowledge_backend

        from api.src.sernia_mcp_host.knowledge import TeamKnowledge
        from api.src.sernia_mcp_host.playbook_review import PlaybookReview

        knowledge_backend.store = TeamKnowledge()
        knowledge_backend.playbook_review = PlaybookReview()
    install_operations()
    from sernia_mcp.app import app as mcp_app

    return mount(api, mcp_app, host)
