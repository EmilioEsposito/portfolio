"""OAuth and MCP across two independent API workers against disposable Postgres.

Run the deployed entry point in clean interpreters. The identity provider and
outbound writes are fakes. A second worker must be able to reuse the first
worker's registration, grant and unclicked approval after a rolling restart.
"""

import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx

CALLBACK = "http://127.0.0.1:8197/callback"
CLERK = "test.clerk.accounts.dev"
CLIENT = "fixture-client"
VERSION = "2026-07-28"
USER = "fixture@serniacapital.com"


class _Form(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.fields = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("type") == "hidden":
            self.fields[attrs["name"]] = attrs.get("value", "")


async def _sign_in(client):
    for path in ("/mcp", "/register", "/token"):
        too_large = await client.post(path, headers={"Content-Length": "1048577"})
        assert too_large.status_code == 413
    issuer = (await client.get("/.well-known/oauth-authorization-server")).json()["issuer"]
    assert issuer.rstrip("/") == str(client.base_url).rstrip("/")
    challenge = await client.post("/mcp")
    assert challenge.status_code == 401
    assert (
        f"{issuer}.well-known/oauth-protected-resource/mcp" in challenge.headers["www-authenticate"]
    )
    metadata = (await client.get("/.well-known/oauth-protected-resource/mcp")).json()
    assert metadata["authorization_servers"] == [issuer]
    assert metadata["resource"] == f"{issuer}mcp"
    registration = await client.post(
        "/register",
        json={
            "client_name": "QA",
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": "none",
        },
    )
    assert registration.status_code == 201
    client_id = registration.json()["client_id"]
    verifier = "v" * 64
    digest = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    start = await client.get(
        "/authorize",
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "state": "client-state",
            "code_challenge_method": "S256",
            "code_challenge": digest,
            "scope": "openid email profile",
        },
    )
    consent = await client.get(start.headers["location"])
    form = _Form(consent.text).fields
    assert form["csrf_token"]
    approved = await client.post("/consent", data={**form, "action": "approve"})
    upstream = urlsplit(approved.headers["location"])
    assert upstream.hostname == CLERK
    params = parse_qs(upstream.query)
    assert params["redirect_uri"] == [f"{issuer}auth/callback"]
    response = await client.get(
        "/auth/callback", params={"state": params["state"][0], "code": "test-code"}
    )
    location = urlsplit(response.headers["location"])
    assert location.geturl().split("?")[0] == CALLBACK
    query = parse_qs(location.query)
    assert query["state"] == ["client-state"] and query["iss"] == [issuer]
    token = await client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": query["code"][0],
            "code_verifier": verifier,
            "redirect_uri": CALLBACK,
        },
    )
    assert token.status_code == 200
    return client_id, token.json()


async def _rpc(client, access, name=None, *, cards=True, **arguments):
    method = "tools/call" if name else "tools/list"
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "qa", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {
            "extensions": {
                "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}
            }
        },
    }
    if not cards:
        meta["io.modelcontextprotocol/clientCapabilities"] = {}
    headers = {
        "Authorization": f"Bearer {access}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": VERSION,
        "Mcp-Method": method,
    }
    params = {"_meta": meta}
    if name:
        headers["Mcp-Name"] = name
        params.update(name=name, arguments=arguments)
    response = await client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )
    assert response.status_code == 200, response.status_code
    if response.headers["content-type"].startswith("text/event-stream"):
        body = next(
            json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
        )
    else:
        body = response.json()
    return body["result"]


def _buttons(value):
    if isinstance(value, dict):
        if value.get("action") == "toolCall":
            yield value["arguments"]
        for child in value.values():
            yield from _buttons(child)
    elif isinstance(value, list):
        for child in value:
            yield from _buttons(child)


def _mock_providers():
    from fastmcp.server.auth.auth import AccessToken
    from sernia_mcp.server import mcp
    from sernia_mcp.tools import approvals

    from api.src.utils import clerk

    @asynccontextmanager
    async def upstream():
        tokens = {
            "access_token": "oat_fixture",
            "refresh_token": "test-refresh",
            "expires_in": 3600,
        }
        yield SimpleNamespace(
            fetch_token=AsyncMock(return_value=tokens), refresh_token=AsyncMock(return_value=tokens)
        )

    async def verify(token):
        assert token == "oat_fixture"
        return AccessToken(
            token=token,
            client_id=CLIENT,
            scopes=["openid", "email", "profile"],
            claims={"email": USER, "sub": "user_test"},
        )

    def authenticate(request, options):
        assert request.headers["authorization"] == "Bearer oat_fixture"
        assert options.accepts_token == ["oauth_token"]
        return SimpleNamespace(
            is_signed_in=True,
            payload={"client_id": CLIENT, "subject": "user_test", "scopes": ["email"]},
        )

    mcp.auth._upstream_oauth_client = upstream
    mcp.auth._token_validator.verify_token = verify
    person = SimpleNamespace(
        id="user_test",
        email_addresses=[
            SimpleNamespace(email_address=USER, verification=SimpleNamespace(status="verified"))
        ],
    )
    clerk.clerk_client = SimpleNamespace(
        authenticate_request=authenticate,
        users=SimpleNamespace(get_async=AsyncMock(return_value=person)),
    )
    approvals.send_email_core = AsyncMock(side_effect=AssertionError("unexpected send"))
    approvals.create_contact_core = AsyncMock(side_effect=AssertionError("unexpected contact"))
    return (
        clerk.clerk_client.users.get_async,
        approvals.send_email_core,
        approvals.create_contact_core,
    )


async def _shared_memory(client, access):
    """A remote write reaches the agent's next run. An agent edit reaches HTTP."""
    from pydantic_ai.models.function import FunctionModel

    from api.src.sernia_ai.config import WORKSPACE_PATH
    from api.src.sernia_ai.general_agent import sernia_agent
    from api.src.sernia_ai.tools import local_mcp
    from api.src.tests.test_rental_listing_tools import _deps, _Script

    assert WORKSPACE_PATH.resolve() == (Path(os.environ["HOME"]) / "workspace").resolve()
    assert local_mcp.ENABLED == {"read_resource"}
    uri = "memory://current"
    wrote = await _rpc(client, access, "write_resource", uri=uri, content="connector-marker")
    assert not wrote.get("isError")
    edit = {
        "path": "/workspace/MEMORY.md",
        "old_text": "connector-marker",
        "new_text": "agent-marker",
    }
    script = _Script(("workspace_edit_file", edit), ("workspace_read_file", {"path": edit["path"]}))
    with sernia_agent.override(native_tools=[]):
        result = await sernia_agent.run(
            "Edit", deps=_deps(WORKSPACE_PATH), model=FunctionModel(script)
        )
    assert result.output == "done"
    assert all("connector-marker" in prompt for prompt in script.instructions)
    read = await _rpc(client, access, "read_resource", uri=uri)
    assert read["content"][0]["text"] == "agent-marker"


async def _worker(previous):
    from sqlalchemy import delete

    import conftest  # noqa: F401  # the root suite's dummy service credentials

    # A fresh worker must start without downloading a vendor schema.
    with patch.object(httpx, "get", side_effect=AssertionError("Unexpected GET during startup")):
        from api.index import app

    from api.src.database.database import engine
    from api.src.sernia_ai.tools import local_mcp
    from api.src.sernia_mcp_host.storage_models import MCPState

    origin = os.environ["SERNIA_MCP_BASE_URL"]
    lookup, send, create = _mock_providers()
    async with (
        app.app.router.lifespan_context(app.app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client,
    ):
        assert (await client.get("/api/health")).status_code == 404
        assert (await client.get("https://api.example.test/api/health")).status_code == 200
        assert (
            await client.get("https://api.example.test/.well-known/oauth-authorization-server")
        ).status_code == 404
        if not previous:
            client_id, token = await _sign_in(client)
            access = token["access_token"]
            tools = (await _rpc(client, access))["tools"]
            names = {tool["name"] for tool in tools}
            assert local_mcp.ALLOWED <= names
            assert "_confirm_create_quo_contact" in names
            assert all(not name.startswith("_confirm_") for name in local_mcp.ALLOWED)
            result = await _rpc(client, access, "rental_listings_read")
            assert not result.get("isError"), result["content"][0]["text"][:120]
            lookup.assert_awaited_once()
            await _shared_memory(client, access)

            # A signed-in client without MCP Apps gets an immediate receipt for
            # an internal email. The next external card must survive a restart.
            send.assert_not_awaited()
            send.side_effect = [SimpleNamespace(to=[USER], message_id="internal-mock")]
            receipt = await _rpc(
                client,
                access,
                "google_send_email",
                cards=False,
                to=[USER],
                subject="internal",
                body="Mock delivery",
            )
            assert not receipt.get("isError")
            assert "internal-mock" in receipt["content"][0]["text"]
            send.assert_awaited_once()
            assert send.await_args.kwargs["to"] == [USER]
            send.reset_mock()
            send.side_effect = AssertionError("unexpected send")
            card = await _rpc(
                client,
                access,
                "google_send_email",
                to=[USER, "nobody@example.invalid"],
                subject="reject",
                body="No delivery",
            )
            args = next(
                args for args in _buttons(card["structuredContent"]) if args["decision"] == "reject"
            )
            contact = await _rpc(
                client,
                access,
                "quo_create_contact",
                first_name="Sandbox",
                last_name="Review",
                company="Sernia Capital LLC",
                phone_numbers=[{"value": "+14125550110"}],
                custom_fields=[{"key": "a" * 24, "value": None}],
            )
            assert "Sernia AI by SMS" in json.dumps(contact["structuredContent"])
            contact_args = next(
                button
                for button in _buttons(contact["structuredContent"])
                if button["decision"] == "reject"
            )
            print("FIXTURE=" + json.dumps([client_id, token, args, contact_args]))
        else:
            client_id, token, args, contact_args = previous
            assert (await _rpc(client, token["access_token"]))["tools"]
            data = {
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": token["refresh_token"],
            }
            fresh = await client.post("/token", data=data)
            assert fresh.status_code == 200
            reused = await client.post("/token", data=data)
            assert reused.status_code == 401 and reused.json()["error"] == "invalid_grant"
            access = fresh.json()["access_token"]
            rejected = await _rpc(client, access, "_confirm_send_email", **args)
            assert rejected["content"][0]["text"].startswith("Cancelled")
            replay = await _rpc(
                client, access, "_confirm_send_email", **{**args, "decision": "approve"}
            )
            assert replay["isError"]
            rejected = await _rpc(client, access, "_confirm_create_quo_contact", **contact_args)
            assert rejected["content"][0]["text"].startswith("Cancelled")
            replay = await _rpc(
                client,
                access,
                "_confirm_create_quo_contact",
                **{**contact_args, "decision": "approve"},
            )
            assert replay["isError"]
            async with engine.begin() as connection:
                await connection.execute(delete(MCPState).where(MCPState.issuer == origin))
        send.assert_not_awaited()
        create.assert_not_awaited()
    await engine.dispose()


def test_rolling_restart(tmp_path):
    hostname = f"{uuid4().hex}.example.test"
    env = {
        key: os.environ[key]
        for key in ("PATH", "DATABASE_URL", "DATABASE_URL_UNPOOLED", "DATABASE_REQUIRE_SSL")
        if key in os.environ
    }
    env.update(
        HOME=str(tmp_path),
        WORKSPACE_PATH=str(tmp_path / "workspace"),
        FASTMCP_HOME=str(tmp_path / "mcp"),
        PYTHON_DOTENV_DISABLED="1",
        SERNIA_AI_LOCAL_MCP_TOOLS="read_resource",
        SERNIA_MCP_HOSTNAME=hostname,
        SERNIA_MCP_BASE_URL=f"https://{hostname}",
        SERNIA_MCP_CLERK_OAUTH_CLIENT_ID=CLIENT,
        FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID=CLIENT,
        FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET="test-only-secret",
        FASTMCP_SERVER_AUTH_CLERK_DOMAIN=CLERK,
        BACKGROUND_AUTOMATION_ENABLED="false",
    )
    state = ""
    for _ in range(2):
        worker = subprocess.run(
            [sys.executable, "-m", "api.src.tests.test_sernia_mcp_e2e"],
            env=env,
            input=state,
            capture_output=True,
            text=True,
            timeout=90,
        )
        assert worker.returncode == 0, worker.stderr[-1800:]
        if not state:
            state = next(
                line[8:] for line in worker.stdout.splitlines() if line.startswith("FIXTURE=")
            )


if __name__ == "__main__":
    request = sys.stdin.read()
    asyncio.run(_worker(json.loads(request) if request else None))
