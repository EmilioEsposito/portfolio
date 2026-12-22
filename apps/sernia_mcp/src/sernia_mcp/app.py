"""ASGI application entrypoint.

Run via uvicorn from Railway / local dev::

    uv run uvicorn sernia_mcp.app:app --host 0.0.0.0 --port 8080

We bypass ``fastmcp run`` because that command builds the Starlette ASGI app
internally and gives us no hook to add inbound-request middleware. Without
inbound-request logging, auth-flow failures are invisible (only the upstream
Clerk httpx calls show in Logfire).

This module exposes a single ``app`` callable that:

  1. Wraps the FastMCP HTTP app with a request-logging middleware so every
     inbound request surfaces in Logfire with method, path, status, latency.
  2. Logs unhandled exceptions explicitly (Starlette swallows some).
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import logfire
from fastmcp.server.http import StarletteWithLifespan, create_streamable_http_app
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.routing import Host, Route

from sernia_mcp import persistence
from sernia_mcp.clients.git_sync import ensure_repo
from sernia_mcp.config import (
    LEGACY_BASE_URL,
    PRODUCTION_BASE_URL,
    SERNIA_MCP_BASE_URL,
    WORKSPACE_PATH,
    is_production,
)
from sernia_mcp.oauth_diagnostics import OAuthDiagnosticsMiddleware, install_jwt_diagnostics
from sernia_mcp.request_limits import RequestBodyLimit
from sernia_mcp.server import _build_auth_provider, health, mcp

install_jwt_diagnostics()


class _RequestLogMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start = time.monotonic()
        with logfire.span(
            "{method} {path}",
            method=request.method,
            path=request.url.path,
        ) as span:
            try:
                response = await call_next(request)
            except Exception:
                logfire.exception(
                    "unhandled exception in request",
                    method=request.method,
                    path=request.url.path,
                )
                raise
            span.set_attribute("http.status_code", response.status_code)
            span.set_attribute("duration_ms", int((time.monotonic() - start) * 1000))
            return response


def _http_app() -> StarletteWithLifespan:
    # Mount /mcp directly. A trailing-slash redirect can drop the bearer header.
    middleware = [Middleware(_RequestLogMiddleware), Middleware(OAuthDiagnosticsMiddleware)]
    primary = mcp.http_app(
        path="/mcp", stateless_http=True, transport="http", middleware=middleware
    )
    # The API serves one origin. The rollback service still owns legacy hosts.
    if persistence.clerk_provider is not None:
        return primary
    if not is_production() or SERNIA_MCP_BASE_URL.rstrip("/") != PRODUCTION_BASE_URL:
        return primary

    # Existing clients pin the Railway issuer and audience. Keep their entire
    # OAuth flow on that host, including discovery, callback and refresh.
    # Never derive an issuer from a request header or share registrations.
    legacy = create_streamable_http_app(
        server=mcp,
        streamable_http_path="/mcp",
        stateless_http=True,
        auth=_build_auth_provider(base_url=LEGACY_BASE_URL),
        middleware=middleware,
    )

    @asynccontextmanager
    async def lifespan(_app):
        async with primary.lifespan(primary), legacy.lifespan(legacy):
            yield

    return StarletteWithLifespan(
        routes=[
            # Railway probes the service with its own internal Host.
            Route("/health", health),
            Host(urlsplit(PRODUCTION_BASE_URL).netloc, app=primary),
            Host(urlsplit(LEGACY_BASE_URL).netloc, app=legacy),
            Host("mcp.sernia.ai", app=legacy),
        ],
        lifespan=lifespan,
    )


app = _http_app()
app.add_middleware(RequestBodyLimit)
_inner_lifespan = app.router.lifespan_context


@asynccontextmanager
async def _wrapped_lifespan(asgi_app):
    """Pull the knowledge workspace from GitHub before FastMCP's session
    manager starts. ``ensure_repo`` is a no-op when
    ``GITHUB_EMILIO_PERSONAL_WRITE_PAT`` is unset (tests + dev), so this is
    safe to wire unconditionally. Errors during pull are logged but never
    crash the server — the workspace falls back to whatever's on local disk.
    """
    try:
        await ensure_repo(WORKSPACE_PATH)
    except Exception:
        logfire.exception("git_sync: ensure_repo failed during startup (non-fatal)")
    async with _inner_lifespan(asgi_app):
        yield


if persistence.clerk_provider is None:
    app.router.lifespan_context = _wrapped_lifespan
