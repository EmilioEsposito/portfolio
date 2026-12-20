"""Durable MCP state, using a disposable database and synthetic OAuth credentials."""

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from fastmcp import settings
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.oauth_proxy.models import ClientCode
from fastmcp.server.auth.providers.clerk import ClerkProvider
from mcp.server.auth.provider import TokenError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from sernia_mcp import config
from sernia_mcp.persistence import ApprovalExpired, ApprovalNotOwned, signing_key
from sqlalchemy import delete, select, update

from api.src.database.database import engine
from api.src.sernia_mcp_host.storage import ApprovalStore, OAuthStore, PostgresClerkProvider
from api.src.sernia_mcp_host.storage_import import import_volume
from api.src.sernia_mcp_host.storage_models import MCPState

pytestmark = pytest.mark.asyncio

SECRET = "fixture-only-oauth-secret"
OWNER = "alice@example.test"
TABLE = MCPState.__table__


@pytest_asyncio.fixture
async def issuer():
    prefix = f"https://{uuid4().hex}.example.test"
    yield prefix
    async with engine.begin() as connection:
        await connection.execute(
            delete(TABLE).where(MCPState.issuer.in_([prefix, prefix + "/other"]))
        )


async def test_issuer_encryption_ttl_and_deletion(issuer):
    catalog = OAuthStore(base_url=issuer, client_secret=SECRET)
    key = "example/code-for-test"
    payload = {"email": OWNER, "access_token": "synthetic-access"}
    await catalog.put(key, payload, collection="session", ttl=60)
    async with engine.connect() as connection:
        stored = (await connection.execute(select(TABLE).where(MCPState.issuer == issuer))).one()
        assert all(x not in str(stored._mapping) for x in (OWNER, key, "synthetic-access"))
    restart = OAuthStore(base_url=issuer + "/", client_secret=SECRET)
    value, ttl = await restart.ttl(key, collection="session")
    assert value == payload and 0 < ttl <= 60
    assert await restart.get(key, collection="other") is None
    other = OAuthStore(base_url=issuer + "/other", client_secret=SECRET)
    assert await other.get(key, collection="session") is None
    rotated = OAuthStore(base_url=issuer, client_secret="different-test-secret")
    assert await rotated.get(key, collection="session") is None
    await restart.put(key, {"updated": True}, collection="session")
    assert await catalog.get(key, collection="session") == {"updated": True}
    assert await restart.delete(key, collection="session")
    assert not await catalog.delete(key, collection="session")
    await catalog.put(key, payload, ttl=0.001)
    await asyncio.sleep(0.01)
    assert await restart.get(key) is None


async def test_ciphertext_cannot_be_relabelled(issuer):
    store = OAuthStore(base_url=issuer, client_secret=SECRET)
    await store.put("test", {"email": OWNER}, collection="original", ttl=30)
    async with engine.begin() as connection:
        await connection.execute(
            update(TABLE).where(MCPState.issuer == issuer).values(collection="oauth:other")
        )
    assert await store.get("test", collection="other") is None


def card():
    return {"type": "email", "owner": OWNER, "created_at": time.time(), "body": "Synthetic card"}


async def test_pending_card_survives_restart_and_is_consumed_once(issuer):
    request = card()
    first = ApprovalStore(base_url=issuer, client_secret=SECRET)
    pending = uuid4().hex
    await first.put(pending, request, ttl=600)
    async with engine.connect() as connection:
        stored = (await connection.execute(select(TABLE).where(MCPState.issuer == issuer))).one()
        assert all(x not in str(stored._mapping) for x in (OWNER, pending, request["body"]))

    second = ApprovalStore(base_url=issuer, client_secret=SECRET)
    other = ApprovalStore(base_url=issuer + "/other", client_secret=SECRET)
    assert await other.take(pending, kind="email", owner=OWNER) is None
    assert await second.take(pending, kind="sms", owner=OWNER) is None
    with pytest.raises(ApprovalNotOwned):
        await second.take(pending, kind="email", owner="other@example.test")
    taken = await asyncio.gather(
        *(store.take(pending, kind="email", owner=OWNER) for store in [first, second, second])
    )
    assert taken.count(request) == 1 and taken.count(None) == 2
    assert await first.take(pending, kind="email", owner=OWNER) is None


async def test_expired_cards_cannot_run_and_are_pruned(issuer):
    state = ApprovalStore(base_url=issuer, client_secret=SECRET)
    old = {**card(), "created_at": time.time() - 601}
    await state.put("expired", old, ttl=600)
    with pytest.raises(ApprovalExpired):
        await state.take("expired", kind="email", owner=OWNER)
    await state.put("stale", old, ttl=600)
    await state.put("current", card(), ttl=600)
    async with engine.connect() as connection:
        assert (
            len((await connection.execute(select(TABLE).where(MCPState.issuer == issuer))).all())
            == 1
        )
    assert await state.take("expired", kind="email", owner=OWNER) is None


def _provider(issuer, *, disk=False):
    if disk:
        # Pin the source to #512 independently. Changing the host's key
        # derivation must fail this rehearsal instead of changing both sides.
        key = None
        if issuer == config.PRODUCTION_BASE_URL:
            key = derive_jwt_key(
                high_entropy_material=SECRET, salt=f"fastmcp-jwt-signing-key:{issuer}"
            )
    else:
        key = signing_key(base_url=issuer, client_secret=SECRET)
    provider_type = ClerkProvider if disk else PostgresClerkProvider
    provider = provider_type(
        domain="fixture.clerk.accounts.dev",
        base_url=issuer,
        client_id="fixture-clerk",
        client_secret=SECRET,
        jwt_signing_key=key,
    )
    provider.get_routes("/mcp")
    return provider


def _fixture_grant():
    callback = "http://127.0.0.1:8197/callback"
    client = OAuthClientInformationFull(
        client_id="test-client-with-dashes",
        redirect_uris=[callback],
        token_endpoint_auth_method="none",
    )
    code = ClientCode(
        code="test-auth-code",
        client_id=client.client_id,
        redirect_uri=callback,
        code_challenge="test",
        code_challenge_method="S256",
        scopes=["openid", "email"],
        idp_tokens={
            "access_token": "upstream-fixture",
            "refresh_token": "upstream-refresh",
            "expires_in": 600,
        },
        expires_at=time.time() + 90,
        created_at=time.time(),
    )
    return client, code


async def test_existing_clerk_registration_access_and_refresh_survive_import(
    issuer, monkeypatch, tmp_path
):
    # Use the real FastMCP volume format and rotation logic. Only Clerk is mocked.
    monkeypatch.setattr(settings, "home", tmp_path)
    monkeypatch.setattr(config, "PRODUCTION_BASE_URL", issuer)
    before = _provider(issuer, disk=True)
    client, code = _fixture_grant()
    await before.register_client(client)
    legacy = _provider(issuer + "/other", disk=True)
    await legacy.register_client(client.model_copy(update={"client_id": "legacy-client"}))
    await before._code_store.put(key=code.code, value=code, ttl=90)
    grant = await before.load_authorization_code(client, code.code)
    session = await before.exchange_authorization_code(client, grant)
    await before._code_store.put(key="in-flight", value=code, ttl=90)
    args = dict(source_home=tmp_path, base_url=issuer, client_secret=SECRET)
    counts = await import_volume(**args)
    assert counts == {
        "oauth:mcp-oauth-proxy-clients": 1,
        "oauth:mcp-jti-mappings": 2,
        "oauth:mcp-upstream-tokens": 1,
        "oauth:mcp-refresh-tokens": 1,
    }
    assert await _provider(issuer).get_client(client.client_id) is None
    assert await import_volume(**args, apply=True) == counts
    with pytest.raises(ValueError, match="already has state"):
        await import_volume(**args, apply=True)
    after = _provider(issuer)
    assert await after.get_client(client.client_id)
    assert await before.get_client(client.client_id)
    assert await legacy.get_client("legacy-client")
    assert await after.get_client("legacy-client") is None
    assert await after._code_store.get(key="in-flight") is None
    assert await _provider(issuer + "/other").get_client(client.client_id) is None

    check = AsyncMock(
        return_value=AccessToken(token="fixture", client_id=client.client_id, scopes=code.scopes)
    )
    monkeypatch.setattr(after._token_validator, "verify_token", check)
    assert await after.verify_token(session.access_token)
    check.assert_awaited_once_with("upstream-fixture")
    refresh = AsyncMock(
        return_value={"access_token": "new-access", "refresh_token": "rotated", "expires_in": 3600}
    )

    @asynccontextmanager
    async def upstream():
        yield SimpleNamespace(refresh_token=refresh)

    monkeypatch.setattr(after, "_upstream_oauth_client", upstream)
    token = await after.load_refresh_token(client, session.refresh_token)
    assert token is not None
    refreshed = await after.exchange_refresh_token(client, token, code.scopes)
    assert refreshed.refresh_token and refreshed.refresh_token != session.refresh_token
    assert await after.load_refresh_token(client, session.refresh_token) is None
    assert await _provider(issuer).load_refresh_token(client, refreshed.refresh_token)
    refresh.assert_awaited_once()


async def test_import_refuses_plaintext_or_incomplete_source(issuer, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "home", tmp_path)
    before = _provider(issuer, disk=True)
    kwargs = dict(source_home=tmp_path, base_url=issuer, client_secret=SECRET, apply=True)
    with pytest.raises(ValueError, match="No live"):
        await import_volume(**kwargs)
    await before.register_client(
        OAuthClientInformationFull(
            client_id="sample-client",
            redirect_uris=["http://127.0.0.1/callback"],
            token_endpoint_auth_method="none",
        )
    )
    data_file = next(tmp_path.glob("oauth-proxy/*/*/*.json"))
    renamed = data_file.rename(data_file.parent / "mismatched.json")
    with pytest.raises(ValueError, match="does not match"):
        await import_volume(**kwargs)
    renamed.rename(data_file)
    (data_file.parent / "unexpected.json").write_text(
        '{"version": 1, "value": {"example": "plain"}}'
    )
    with pytest.raises(ValueError, match="Expected encrypted"):
        await import_volume(**kwargs)
    assert await _provider(issuer).get_client("sample-client") is None


async def test_concurrent_grant_redemption_is_single_use_across_workers(issuer, monkeypatch):
    first, second = _provider(issuer), _provider(issuer)
    client, code = _fixture_grant()
    await first._code_store.put(key=code.code, value=code, ttl=90)
    # Both workers may finish SDK validation before either starts the exchange.
    grant = await first.load_authorization_code(client, code.code)
    duplicate = await second.load_authorization_code(client, code.code)
    results = await asyncio.gather(
        first.exchange_authorization_code(client, grant),
        second.exchange_authorization_code(client, duplicate),
        return_exceptions=True,
    )
    assert sum(isinstance(result, OAuthToken) for result in results) == 1
    assert any(isinstance(r, TokenError) and r.error == "invalid_grant" for r in results)
    session = next(r for r in results if isinstance(r, OAuthToken))
    assert await first._code_store.get(key=code.code) is None

    # Hold one request inside the mock provider. A second must be rejected
    # *without* waiting on its network call or contacting Clerk a second time.
    started, finish = asyncio.Event(), asyncio.Event()

    async def delayed(**kwargs):
        started.set()
        await finish.wait()
        return {"access_token": "new-access", "refresh_token": "rotated", "expires_in": 3600}

    refresh = AsyncMock(side_effect=delayed)

    @asynccontextmanager
    async def upstream():
        yield SimpleNamespace(refresh_token=refresh)

    for provider in (first, second):
        monkeypatch.setattr(provider, "_upstream_oauth_client", upstream)
    token = await first.load_refresh_token(client, session.refresh_token)
    renewal = asyncio.create_task(first.exchange_refresh_token(client, token, code.scopes))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        for provider in (first, second):
            with pytest.raises(TokenError) as error:
                await asyncio.wait_for(
                    provider.exchange_refresh_token(client, token, code.scopes), timeout=3
                )
            assert error.value.error == "invalid_grant"
    finally:
        finish.set()
        fresh = await renewal
    refresh.assert_awaited_once()
    assert await second.load_refresh_token(client, fresh.refresh_token)
    assert await first.load_refresh_token(client, session.refresh_token) is None


async def test_failed_exchange_does_not_partially_commit_or_stick(issuer, monkeypatch):
    provider = _provider(issuer)
    client, code = _fixture_grant()
    await provider._code_store.put(key=code.code, value=code, ttl=90)
    grant = await provider.load_authorization_code(client, code.code)
    with monkeypatch.context() as failed:
        # Fail after FastMCP has consumed the code and written upstream state.
        failed.setattr(
            provider, "_extract_upstream_claims", AsyncMock(side_effect=TokenError("invalid_grant"))
        )
        with pytest.raises(TokenError) as error:
            await provider.exchange_authorization_code(client, grant)
        assert error.value.error == "invalid_grant"
    async with engine.connect() as connection:
        collections = await connection.scalars(
            select(MCPState.collection).where(MCPState.issuer == issuer)
        )
        assert list(collections) == ["oauth:mcp-authorization-codes"]
    session = await provider.exchange_authorization_code(client, grant)
    assert await provider.load_refresh_token(client, session.refresh_token)
