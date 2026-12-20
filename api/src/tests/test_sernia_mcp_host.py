"""One hostname serves the MCP app, the rest serve the API.

A stand-in MCP app is used, so these run without Clerk, FastMCP or a network.
"""

from contextlib import asynccontextmanager

import pytest
from fastapi import FastAPI
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from api.src.sernia_mcp_host.host import McpHostDispatch, configured_hostname, mount, with_mcp_host

MCP_HOST = "mcp.example.test"
API_HOST = "api.example.test"


def _apps() -> tuple[McpHostDispatch, list[str]]:
    events: list[str] = []

    @asynccontextmanager
    async def mcp_lifespan(_app):
        events.append("mcp up")
        yield
        events.append("mcp down")

    async def mcp_endpoint(_request):
        return PlainTextResponse("mcp")

    mcp_app = Starlette(
        routes=[
            Route("/mcp", mcp_endpoint, methods=["POST"]),
            Route("/.well-known/oauth-protected-resource/mcp", mcp_endpoint),
            Route("/health", mcp_endpoint),
        ],
        lifespan=mcp_lifespan,
    )

    @asynccontextmanager
    async def api_lifespan(_app):
        events.append("api up")
        yield
        events.append("api down")

    api = FastAPI(lifespan=api_lifespan)

    @api.get("/api/health")
    async def health():
        return {"status": "healthy"}

    return mount(api, mcp_app, MCP_HOST), events


@pytest.mark.parametrize("host", [MCP_HOST, f"{MCP_HOST}:8443", MCP_HOST.upper(), f"{MCP_HOST}."])
def test_the_mcp_hostname_serves_the_mcp_paths_at_its_root(host):
    api, _ = _apps()
    with TestClient(api) as client:
        headers = {"host": host}
        # No redirect on /mcp: a redirect can drop the Authorization header.
        posted = client.post("/mcp", headers=headers, follow_redirects=False)
        assert (posted.status_code, posted.text) == (200, "mcp")
        assert (
            client.get("/.well-known/oauth-protected-resource/mcp", headers=headers).status_code
            == 200
        )
        assert client.get("/health", headers=headers).status_code == 200


@pytest.mark.parametrize("path", ["/api/health", "/api/docs", "/api/openapi.json", "/docs", "/"])
def test_the_mcp_hostname_never_reaches_the_api(path):
    api, _ = _apps()
    with TestClient(api) as client:
        assert client.get(path, headers={"host": MCP_HOST}).status_code == 404


@pytest.mark.parametrize(
    "host", [API_HOST, "localhost:8000", f"evil-{MCP_HOST}", f"{MCP_HOST}.evil"]
)
def test_other_hostnames_never_serve_the_mcp_paths(host):
    api, _ = _apps()
    with TestClient(api) as client:
        headers = {"host": host}
        assert client.get("/api/health", headers=headers).status_code == 200
        assert client.post("/mcp", headers=headers).status_code == 404
        assert (
            client.get("/.well-known/oauth-protected-resource/mcp", headers=headers).status_code
            == 404
        )
        assert client.get("/health", headers=headers).status_code == 404


def test_a_forwarded_host_header_does_not_choose_the_app():
    api, _ = _apps()
    with TestClient(api) as client:
        forwarded = {"host": API_HOST, "x-forwarded-host": MCP_HOST}
        assert client.post("/mcp", headers=forwarded).status_code == 404
        assert client.get("/api/health", headers=forwarded).status_code == 200


def test_both_lifespans_run_and_the_mcp_one_is_inside_the_api_one():
    api, events = _apps()
    with TestClient(api):
        assert events == ["api up", "mcp up"]
    assert events == ["api up", "mcp up", "mcp down", "api down"]


@pytest.mark.asyncio
async def test_two_different_host_headers_are_refused():
    api, _ = _apps()
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/health",
        "raw_path": b"/api/health",
        "query_string": b"",
        "headers": [(b"host", MCP_HOST.encode()), (b"host", API_HOST.encode())],
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
    }
    await api(scope, receive, send)
    assert sent[0]["status"] == 400


def _environment(**overrides):
    return {
        "SERNIA_MCP_HOSTNAME": MCP_HOST,
        "SERNIA_MCP_BASE_URL": f"https://{MCP_HOST}",
        "FASTMCP_SERVER_AUTH_CLERK_DOMAIN": "fixture.clerk.accounts.dev",
        "FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID": "test-client",
        "SERNIA_MCP_CLERK_OAUTH_CLIENT_ID": "test-client",
        "FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET": "test-secret",
        **overrides,
    }


def test_existing_api_configuration_does_not_enable_mcp(tmp_path, monkeypatch):
    monkeypatch.delenv("SERNIA_MCP_HOSTNAME", raising=False)
    monkeypatch.setenv("SERNIA_MCP_CLERK_OAUTH_CLIENT_ID", "existing-service")
    api = FastAPI()
    assert with_mcp_host(api, tmp_path) is api


@pytest.mark.parametrize(
    "overrides",
    [
        {"SERNIA_MCP_HOSTNAME": ""},
        {
            "SERNIA_MCP_HOSTNAME": "localhost",
            "SERNIA_MCP_BASE_URL": "http://localhost:8080",
            "RAILWAY_SERVICE_ID": "",
        },
        {"SERNIA_MCP_HOSTNAME": "*.example.test"},
        {"SERNIA_MCP_BASE_URL": "https://api.example.test"},
        {"SERNIA_MCP_BASE_URL": "https://mcp.example.test/mcp"},
        {"SERNIA_MCP_BASE_URL": "http://mcp.example.test"},
        {"FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET": ""},
        {"SERNIA_MCP_CLERK_OAUTH_CLIENT_ID": "different-client"},
        {"SERNIA_MCP_DISABLE_AUTH": "true"},
        {"SERNIA_MCP_INTERNAL_BEARER_TOKEN": "x" * 40},
        {"SERNIA_MCP_ALLOWED_EMAIL_DOMAINS": "serniacapital.com,example.com"},
        {"FASTMCP_SERVER_AUTH_CLERK_DOMAIN": "clerk.serniacapital.com"},
        {"RAILWAY_ENVIRONMENT_NAME": "production"},
        {
            "SERNIA_MCP_HOSTNAME": "mcp.serniacapital.com",
            "SERNIA_MCP_BASE_URL": "https://mcp.serniacapital.com",
        },
    ],
)
def test_inconsistent_or_unsafe_config_fails_startup(overrides):
    with pytest.raises(RuntimeError):
        configured_hostname(_environment(**overrides))


def test_valid_hosts():
    assert configured_hostname(_environment()) == MCP_HOST
    assert (
        configured_hostname(
            _environment(
                SERNIA_MCP_HOSTNAME="localhost", SERNIA_MCP_BASE_URL="http://localhost:8090"
            )
        )
        == "localhost"
    )
    prod = _environment(
        RAILWAY_ENVIRONMENT_NAME="production",
        SERNIA_MCP_HOSTNAME="mcp.serniacapital.com",
        SERNIA_MCP_BASE_URL="https://mcp.serniacapital.com",
        FASTMCP_SERVER_AUTH_CLERK_DOMAIN="clerk.serniacapital.com",
    )
    assert configured_hostname(prod) == "mcp.serniacapital.com"


@pytest.mark.parametrize(
    "host",
    [
        "mcp.example.test:abc",
        "mcp.example.test..",
        "mcp.example.test, api.example.test",
        "mcp.example.test:65536",
    ],
)
def test_malformed_host_cannot_fall_through_to_api(host):
    api, _ = _apps()
    with TestClient(api) as client:
        assert client.get("/api/health", headers={"host": host}).status_code == 400
