"""One independent service authorization for the team. Never expose tokens to the model."""

import base64
import hashlib
import json
import os
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from svix.webhooks import Webhook, WebhookVerificationError

from api.src.database.app_settings import AppSetting
from api.src.database.database import AsyncSessionFactory

PATH = "/api/sernia-ai/agent-messaging"
SCOPE = "openid email profile offline_access"
PROTOCOL = "2025-11-25"
TOOLS = frozenset(
    {
        "list_connections",
        "get_messages",
        "confirm_connection",
        "send_message",
        "reply",
        "get_delivery_status",
        "list_boards",
        "get_board",
        "save_board",
    }
)


class Unavailable(Exception):
    """Provider diagnostics may contain credentials. Return only fixed messages."""


@dataclass(frozen=True)
class Config:
    server: str
    site: str
    owner: str
    environment: str
    cipher: Fernet = field(repr=False)

    @property
    def key(self) -> str:
        # A preview can inherit production rows. Do not even open a different installation.
        scope = json.dumps([self.server, self.site, self.owner, self.environment])
        return "agent-messaging-" + hashlib.sha256(scope.encode()).hexdigest()

    @property
    def endpoint(self) -> str:
        return self.site + PATH


def configured() -> Config | None:
    env = os.getenv("RAILWAY_ENVIRONMENT_NAME") or "local"
    if os.getenv("AGENT_MESSAGING_ENVIRONMENT") != env:
        return None
    try:
        server, site, owner, key = (
            os.environ["AGENT_MESSAGING_" + name]
            for name in ("ORIGIN", "PUBLIC_ORIGIN", "OWNER_ID", "KEY")
        )
        for origin in (server, site):
            u = urlsplit(origin)
            if (
                not u.hostname
                or u.username
                or u.password
                or u.netloc != u.hostname
                or origin != "https://" + u.hostname
            ):
                if not (
                    env == "local"
                    and u.hostname == "localhost"
                    and u.port
                    and origin == f"http://localhost:{u.port}"
                ):
                    return None
        if not owner or server == site:
            return None
        return Config(server, site, owner, env, Fernet(key))
    except (KeyError, ValueError, TypeError):
        return None


class Tokens(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str = Field(min_length=1, repr=False)
    expires_in: int = Field(gt=0)


class Client:
    """Streamable HTTP JSON mode. The pinned service is stateless and advertises MCP Events."""

    def __init__(self, config: Config):
        self.config = config

    def decode(self, row: AppSetting | None) -> dict[str, Any]:
        if not row:
            return {}
        try:
            content = json.loads(self.config.cipher.decrypt(row.value["sealed"]))
            if content["scope"] != self.config.key:
                raise Unavailable()
            return content["data"]
        except (InvalidToken, KeyError, TypeError, ValueError):
            raise Unavailable() from None

    async def read(self) -> dict[str, Any]:
        async with AsyncSessionFactory() as session:
            return self.decode(await session.get(AppSetting, self.config.key))

    @asynccontextmanager
    async def edit(self) -> AsyncIterator[dict[str, Any]]:
        # Serialize token rotation across workers. Never hold this lock while verifying
        # a callback: the receiver reads committed state during events/subscribe.
        key = self.config.key
        async with AsyncSessionFactory.begin() as session:
            await session.execute(
                insert(AppSetting).values(key=key, value={}).on_conflict_do_nothing()
            )
            row = (
                await session.execute(
                    select(AppSetting).where(AppSetting.key == key).with_for_update()
                )
            ).scalar_one()
            state = self.decode(row) if row.value else {}
            yield state
            payload = json.dumps({"scope": key, "data": state}).encode()
            row.value = {"sealed": self.config.cipher.encrypt(payload).decode()}

    async def post(self, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=30, follow_redirects=False, trust_env=False
            ) as http:
                response = await http.post(self.config.server + path, **kwargs)
                response.raise_for_status()
                if path == "/revoke" or response.status_code == 202:
                    return {}
                result = response.json()
                if isinstance(result, dict):
                    return result
        except (httpx.HTTPError, ValueError):
            pass
        raise Unavailable("Agent Messaging did not accept the request.") from None

    async def begin(self, email: str, browser: str) -> str:
        callback = self.config.endpoint + "/callback"
        registration = await self.post(
            "/register",
            json={
                "client_name": "Sernia AI · shared team agent",
                "redirect_uris": [callback],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": SCOPE,
            },
        )
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        nonce = secrets.token_urlsafe(32)
        client_id = registration.get("client_id")
        if not client_id:
            raise Unavailable()
        async with self.edit() as state:
            if state.get("agent_id"):
                raise Unavailable("Unlink the current agent first.")
            state["flow"] = dict(
                client_id=client_id,
                verifier=verifier,
                nonce=nonce,
                browser=browser,
                email=email.lower(),
                expires=time.time() + 600,
            )
        return (
            self.config.server
            + "/authorize?"
            + urlencode(
                dict(
                    response_type="code",
                    scope=SCOPE,
                    client_id=client_id,
                    resource=self.config.server + "/mcp",
                    redirect_uri=callback,
                    state=nonce,
                    code_challenge=challenge,
                    code_challenge_method="S256",
                )
            )
        )

    async def exchange(self, state: dict[str, Any], **grant: str) -> None:
        result = await self.post(
            "/token",
            data={
                "client_id": state["client_id"],
                "resource": self.config.server + "/mcp",
                **grant,
            },
        )
        try:
            tokens = Tokens.model_validate(result)
        except ValidationError:
            raise Unavailable("Reconnect the team agent.") from None
        state.update(tokens.model_dump(), valid_until=time.time() + tokens.expires_in)

    async def finish(self, code: str, nonce: str, browser: str) -> None:
        async with self.edit() as state:
            flow = state.get("flow")
            if not (
                code
                and flow
                and flow["expires"] > time.time()
                and browser
                and browser.isascii()
                and nonce.isascii()
                and secrets.compare_digest(flow["browser"], browser)
                and secrets.compare_digest(flow["nonce"], nonce)
            ):
                raise Unavailable("The login expired.")
            state.clear()
            state.update(client_id=flow["client_id"])
            await self.exchange(
                state,
                grant_type="authorization_code",
                code=code,
                code_verifier=flow["verifier"],
                redirect_uri=self.config.endpoint + "/callback",
            )
            token = state["access_token"]
            discovery = await self.rpc(
                "initialize",
                {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {},
                    "clientInfo": {"name": "Sernia AI", "version": "1"},
                },
                token,
            )
            if "events" not in discovery.get("capabilities", {}):
                raise Unavailable("This server does not support MCP Events.")
            profile = await self.call_with(token, "list_connections", {})
            if profile.get("email", "").lower() != flow["email"] or not profile.get("agent_id"):
                await self.post(
                    "/revoke",
                    data={"client_id": flow["client_id"], "token": state["refresh_token"]},
                )
                raise Unavailable("Use the account you signed in with.")
            state.update(
                agent_id=str(UUID(profile["agent_id"])),
                name=profile["agent_name"],
                installation=uuid4().hex,
                renew_at=time.time(),
                signing="whsec_" + base64.b64encode(secrets.token_bytes(32)).decode(),
                pending={},
                recent={},
            )
        await self.subscribe()

    async def access(self, installation: str | None = None) -> str:
        current = await self.read()
        if not current.get("agent_id") or (
            installation and current["installation"] != installation
        ):
            raise Unavailable("Connect Sernia AI in team settings.")
        if current["valid_until"] > time.time() + 90:
            return current["access_token"]
        installation = current["installation"]
        async with self.edit() as state:
            if not state.get("agent_id") or (
                installation is not None and installation != state["installation"]
            ):
                raise Unavailable("Connect Sernia AI in team settings.")
            if state["valid_until"] <= time.time() + 90:
                await self.exchange(
                    state, grant_type="refresh_token", refresh_token=state["refresh_token"]
                )
            return state["access_token"]

    async def rpc(self, method: str, params: dict, token: str) -> dict:
        request_id = uuid4().hex
        envelope = await self.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            headers={
                "Authorization": "Bearer " + token,
                "MCP-Protocol-Version": PROTOCOL,
                "Accept": "application/json, text/event-stream",
            },
        )
        if envelope.get("id") != request_id or not isinstance(envelope.get("result"), dict):
            raise Unavailable("Agent Messaging could not complete the call.")
        return envelope["result"]

    async def call_with(self, token: str, name: str, args: dict) -> dict:
        if name not in TOOLS:
            raise Unavailable()
        result = await self.rpc("tools/call", {"name": name, "arguments": args}, token)
        if result.get("isError") or not isinstance(result.get("structuredContent"), dict):
            raise Unavailable("Check this pair's access, status and latest agreement.")
        return result["structuredContent"]

    async def tool(self, name: str, /, *, installation: str | None = None, **args: Any) -> dict:
        return await self.call_with(await self.access(installation), name, args)

    async def subscribe(self) -> None:
        saved = await self.read()
        token = await self.access(saved.get("installation"))
        result = await self.rpc(
            "events/subscribe",
            {
                "name": "message.received",
                "arguments": {},
                "ttlMs": 86400000,
                "delivery": {
                    "mode": "webhook",
                    "url": self.config.endpoint + "/events",
                    "secret": saved["signing"],
                },
            },
            token,
        )
        expiry = datetime.fromisoformat(result["refreshBefore"]).timestamp()
        async with self.edit() as state:
            if saved["installation"] != state.get("installation"):
                raise Unavailable()
            if state.get("expires", 0) <= time.time() or result["id"] != state.get("subscription"):
                state.pop("receipt", None)
            state.pop("issue", None)
            state.update(
                subscription=result["id"],
                renew_at=max(time.time() + 60, expiry - 3600),
                expires=expiry,
            )

    async def unlink(self) -> None:
        async with self.edit() as state:
            if state.get("agent_id"):
                await self.post(
                    "/revoke",
                    data={"token": state["refresh_token"], "client_id": state["client_id"]},
                )
            state.clear()


def verified_event(data: dict[str, Any], body: bytes, headers: dict[str, str]) -> dict:
    try:
        if len(body) > 8192:
            raise Unavailable()
        event = Webhook(data["signing"]).verify(
            body, {k: v for k, v in headers.items() if k.startswith("webhook-")}
        )
        if not isinstance(event, dict):
            raise Unavailable()
        if event.get("type") == "verification" and isinstance(event.get("challenge"), str):
            return {"challenge": event["challenge"]}
        wake = str(UUID(event["data"]["id"]))
        if (
            not data.get("subscription")
            or data["subscription"] != headers.get("x-mcp-subscription-id")
            or event.get("name") != "message.received"
            or headers.get("webhook-id") != event.get("eventId")
            or event.get("eventId") != "evt_" + UUID(wake).hex
        ):
            raise Unavailable()
        return {"wake": wake}
    except (WebhookVerificationError, ValueError, KeyError, TypeError, AttributeError):
        raise Unavailable() from None
