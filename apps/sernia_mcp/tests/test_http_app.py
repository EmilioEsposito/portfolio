"""Boot the ASGI ``http_app`` in-process and assert basic endpoints respond.

Uses httpx's ASGITransport so we don't need a running uvicorn — the test
runs the full FastMCP HTTP request/response pipeline against the in-process
app, which is the same pipeline production traffic hits.
"""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.parametrize("path", ["/mcp", "/register", "/token"])
async def test_connector_rejects_large_uploads_before_parsing(monkeypatch, path):
    from sernia_mcp import request_limits
    from sernia_mcp.app import app as application

    monkeypatch.setattr(request_limits, "DEFAULT_BODY_BYTES", 4)

    async def chunks():
        yield b"1234"
        yield b"5"
        pytest.fail("The connector continued reading an oversized upload")

    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.post(path, content=chunks())).status_code == 413


@pytest.mark.asyncio
async def test_mcp_endpoint_no_redirect_on_canonical_path():
    """``POST /mcp`` must respond directly (not 307) — Claude posts there.

    A 307 here would cause the connector to fail post-auth: many HTTP clients
    drop the Authorization header when following redirects, so the redirected
    request would arrive unauthenticated and the bearer challenge would loop.
    """
    from sernia_mcp.app import app as application

    transport = httpx.ASGITransport(app=application)

    async with application.lifespan(application):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/mcp", content=b"{}")
            assert resp.status_code != 307, (
                f"POST /mcp should not redirect, got 307 → {resp.headers.get('location')}"
            )
            assert resp.status_code != 404, "POST /mcp should be mounted, got 404"


@pytest.mark.asyncio
async def test_icon_endpoint_serves_png():
    """``/icon.png`` must serve the PNG referenced by the MCP server icons field."""
    from sernia_mcp.app import app as application

    transport = httpx.ASGITransport(app=application)

    async with application.lifespan(application):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/icon.png")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/png")
    assert resp.content[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "clerk,bearer,label",
    [
        (False, False, "unauthenticated"),
        (True, False, "clerk-oauth"),
        (False, True, "bearer"),
        (True, True, "clerk-oauth+bearer"),
    ],
)
async def test_health_endpoint_returns_200(monkeypatch, clerk, bearer, label):
    """Railway healthcheck hits this — must respond 200 OK on GET."""
    from sernia_mcp import server
    from sernia_mcp.app import app as application

    # Boot flags are captured at import time. Cover every supported mode explicitly
    # rather than letting whichever auth test imported server first choose this case.
    monkeypatch.setattr(server.mcp, "auth", object() if clerk or bearer else None)
    monkeypatch.setattr(server, "_clerk_on", clerk)
    monkeypatch.setattr(server, "_bearer_on", bearer)

    transport = httpx.ASGITransport(app=application)

    async with application.lifespan(application):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.get("/health")

    assert resp.status_code == 200, f"/health returned {resp.status_code}"
    body = resp.json()
    assert body["status"] == "ok"
    assert body["service"] == "sernia-mcp"
    assert "version" in body
    assert body["auth"] == label


async def test_production_cutover_preserves_legacy_oauth_and_isolates_new_issuer(
    monkeypatch, tmp_path
):
    """Run both real OAuth stacks on the same temporary encrypted volume."""
    from fastmcp import settings
    from joserfc.errors import JoseError

    from sernia_mcp import app, server
    from sernia_mcp.config import LEGACY_BASE_URL, PRODUCTION_BASE_URL

    monkeypatch.setattr(settings, "home", tmp_path)
    for name, value in {
        "RAILWAY_ENVIRONMENT_NAME": "production",
        "FASTMCP_SERVER_AUTH_CLERK_DOMAIN": "test.clerk.accounts.dev",
        "FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID": "test-client",
        "FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET": "test-upstream-secret",
        "SERNIA_MCP_BASE_URL": LEGACY_BASE_URL,
    }.items():
        monkeypatch.setenv(name, value)

    before = server._build_auth_provider()
    before.get_routes("/mcp")
    token = before.jwt_issuer.issue_access_token("fixture", ["openid"], "test-id")

    monkeypatch.setenv("SERNIA_MCP_BASE_URL", PRODUCTION_BASE_URL)
    monkeypatch.setattr(app, "SERNIA_MCP_BASE_URL", PRODUCTION_BASE_URL)
    monkeypatch.setattr(server.mcp, "auth", server._build_auth_provider())
    application = app._http_app()
    transport = httpx.ASGITransport(app=application)
    async with application.lifespan(application), httpx.AsyncClient(transport=transport) as client:
        for base in [LEGACY_BASE_URL, PRODUCTION_BASE_URL]:
            metadata = (await client.get(base + "/.well-known/oauth-authorization-server")).json()
            resource_url = base + "/.well-known/oauth-protected-resource/mcp"
            resource = (await client.get(resource_url)).json()
            assert metadata["issuer"] == base + "/"
            assert metadata["token_endpoint"] == base + "/token"
            assert resource["authorization_servers"] == [metadata["issuer"]]
            assert resource["resource"] == base + "/mcp"
            challenge = await client.post(base + "/mcp", json={})
            assert challenge.status_code == 401
            assert resource_url in challenge.headers["www-authenticate"]

        registration = await client.post(
            LEGACY_BASE_URL + "/register",
            json={
                "client_name": "Legacy",
                "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
                "token_endpoint_auth_method": "none",
            },
        )
        assert registration.status_code == 201
        client_id = registration.json()["client_id"]
        assert await before.get_client(client_id) is not None
        assert await server.mcp.auth.get_client(client_id) is None
        with pytest.raises(JoseError):
            server.mcp.auth.jwt_issuer.verify_token(token)
        assert (await client.get("http://healthcheck.railway.app/health")).status_code == 200
        assert (await client.post("https://unknown.example/mcp", json={})).status_code == 404
        alias = await client.get("https://mcp.sernia.ai/.well-known/oauth-authorization-server")
        assert alias.json()["issuer"] == LEGACY_BASE_URL + "/"
