"""MCP OAuth and approval state on the API's existing Postgres pool.

No raw lookup keys (which may be OAuth codes), user identities or payloads in
SQL. Bind each encrypted value to its issuer, purpose, lookup key and expiry.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.providers.clerk import ClerkProvider
from key_value.aio._utils.managed_entry import ManagedEntry
from key_value.aio.stores.base import BaseStore
from mcp.server.auth.provider import AuthorizationCode, RefreshToken, TokenError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from sernia_mcp.persistence import ApprovalExpired, ApprovalNotOwned, signing_key
from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from api.src.database.database import engine
from api.src.sernia_mcp_host.storage_models import MCPState

_TABLE = MCPState.__table__


class _EncryptedState:
    def __init__(self, *, base_url: str, client_secret: str) -> None:
        self.issuer = base_url.rstrip("/")
        if not self.issuer:
            raise ValueError("MCP state requires an issuer")
        self._transaction: ContextVar[AsyncConnection | None] = ContextVar(
            "mcp_grant_transaction", default=None
        )
        signing = signing_key(base_url=self.issuer, client_secret=client_secret)
        self._fernet = Fernet(
            derive_jwt_key(
                high_entropy_material=signing.decode(),
                salt=f"sernia-mcp-postgres-v1:{self.issuer}",
            )
        )

    def _row(
        self,
        collection: str,
        key_digest: bytes,
        value: dict[str, Any],
        expires_at: datetime | None,
    ) -> dict[str, Any]:
        expiry = expires_at.astimezone(UTC).isoformat() if expires_at else None
        envelope = [self.issuer, collection, key_digest.hex(), expiry, value]
        return {
            "issuer": self.issuer,
            "collection": collection,
            "key_digest": key_digest,
            "ciphertext": self._fernet.encrypt(json.dumps(envelope).encode()),
            "expires_at": expires_at,
        }

    def _read(
        self, collection: str, key_digest: bytes, ciphertext: bytes, expires_at: datetime | None
    ) -> dict[str, Any]:
        expiry = expires_at.astimezone(UTC).isoformat() if expires_at else None
        *binding, value = json.loads(self._fernet.decrypt(ciphertext))
        if binding != [self.issuer, collection, key_digest.hex(), expiry] or not isinstance(
            value, dict
        ):
            raise InvalidToken
        return value

    def _matches(self, collection: str, key_digest: bytes) -> ColumnElement[bool]:
        return (
            (MCPState.issuer == self.issuer)
            & (MCPState.collection == collection)
            & (MCPState.key_digest == key_digest)
        )

    @asynccontextmanager
    async def _connection(self) -> AsyncIterator[AsyncConnection]:
        # FastMCP performs a sequence of separate store calls per exchange.
        # Reuse this task's grant transaction for all of them, including deletes.
        if (active := self._transaction.get()) is not None:
            yield active
        else:
            async with engine.begin() as connection:
                yield connection

    async def _store(self, row: dict[str, Any], *, replace: bool) -> None:
        query = insert(_TABLE).values(row)
        if replace:
            query = query.on_conflict_do_update(
                index_elements=_TABLE.primary_key.columns,
                set_={
                    "ciphertext": query.excluded.ciphertext,
                    "expires_at": query.excluded.expires_at,
                },
            )
        async with self._connection() as connection:
            # Expiration is enforced on read even when no writes occur. Clean
            # up opportunistically on write without another scheduled process.
            await connection.execute(
                delete(_TABLE).where(
                    MCPState.issuer == self.issuer, MCPState.expires_at <= func.now()
                )
            )
            await connection.execute(query)


class OAuthStore(_EncryptedState, BaseStore):
    """FastMCP's async key-value interface, including TTL and bulk operations."""

    def __init__(self, *, base_url: str, client_secret: str) -> None:
        _EncryptedState.__init__(self, base_url=base_url, client_secret=client_secret)
        BaseStore.__init__(self, stable_api=True)

    @staticmethod
    def _digest(key: str) -> bytes:
        return hashlib.sha256(key.encode()).digest()

    def entry_row(self, collection: str, key: str, entry: ManagedEntry) -> dict[str, Any]:
        """Prepare the same encrypted entry for single writes and bulk import."""
        return self._row(
            f"oauth:{collection}",
            self._digest(key),
            entry.value_as_dict,
            entry.expires_at,
        )

    async def _put_managed_entry(
        self, *, collection: str, key: str, managed_entry: ManagedEntry
    ) -> None:
        await self._store(self.entry_row(collection, key, managed_entry), replace=True)

    async def _get_managed_entry(self, *, collection: str, key: str) -> ManagedEntry | None:
        name, digest = f"oauth:{collection}", self._digest(key)
        async with self._connection() as connection:
            row = (
                await connection.execute(
                    select(MCPState.ciphertext, MCPState.expires_at).where(
                        self._matches(name, digest)
                    )
                )
            ).one_or_none()
        if row is None:
            return None
        try:
            value = self._read(name, digest, row.ciphertext, row.expires_at)
        except InvalidToken:
            # Match FastMCP's file store on key rotation. Never accept plaintext.
            return None
        return ManagedEntry(value=value, expires_at=row.expires_at)

    async def _delete_managed_entry(self, *, collection: str, key: str) -> bool:
        async with self._connection() as connection:
            result = await connection.execute(
                delete(_TABLE).where(self._matches(f"oauth:{collection}", self._digest(key)))
            )
        return result.rowcount == 1

    async def redeem(
        self, collection: str, key: str, exchange: Callable[[], Awaitable[OAuthToken]]
    ) -> OAuthToken:
        """Exactly one exchange can redeem a validated grant, even across workers."""
        # Use native transaction contexts. Generator contexts may try to set
        # __traceback__ on the SDK's frozen TokenError, obscuring invalid_grant.
        async with engine.connect() as connection, connection.begin():
            # A duplicate must not wait for the first caller's upstream request.
            lock = (
                select(MCPState.key_digest)
                .where(
                    self._matches(f"oauth:{collection}", self._digest(key)),
                    MCPState.expires_at > func.clock_timestamp(),
                )
                .with_for_update(skip_locked=True)
            )
            if await connection.scalar(lock) is None:
                raise TokenError("invalid_grant", "Grant missing, expired or already in use")
            token = self._transaction.set(connection)
            try:
                return await exchange()
            finally:
                self._transaction.reset(token)


class PostgresClerkProvider(ClerkProvider):
    """Keep FastMCP's exchange logic and the SDK's client, scope and PKCE checks."""

    def __init__(self, *, base_url: str, client_secret: str, **kwargs: Any) -> None:
        self._oauth_state = OAuthStore(base_url=base_url, client_secret=client_secret)
        super().__init__(
            base_url=base_url,
            client_secret=client_secret,
            client_storage=self._oauth_state,
            **kwargs,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        return await self._oauth_state.redeem(
            "mcp-authorization-codes",
            authorization_code.code,
            partial(super().exchange_authorization_code, client, authorization_code),
        )

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        # FastMCP stores refresh metadata under the hex digest of the token.
        key = hashlib.sha256(refresh_token.token.encode()).hexdigest()
        return await self._oauth_state.redeem(
            "mcp-refresh-tokens",
            key,
            partial(super().exchange_refresh_token, client, refresh_token, scopes),
        )


class ApprovalStore(_EncryptedState):
    """Durable single-use cards. A successful claim commits before any side effect."""

    async def put(self, pending_id: str, record: dict[str, Any], *, ttl: int) -> None:
        expires_at = datetime.fromtimestamp(record["created_at"], UTC) + timedelta(seconds=ttl)
        row = self._row(
            f"approval:{record['type']}",
            hashlib.sha256(pending_id.encode()).digest(),
            record,
            expires_at,
        )
        await self._store(row, replace=False)

    async def take(self, pending_id: str, *, kind: str, owner: str) -> dict[str, Any] | None:
        name, digest = f"approval:{kind}", hashlib.sha256(pending_id.encode()).digest()
        async with engine.begin() as connection:
            # DELETE RETURNING serializes racing clicks. A different user or a
            # bad ciphertext raises *inside* the transaction, rolling back deletion.
            row = (
                await connection.execute(
                    delete(_TABLE)
                    .where(self._matches(name, digest))
                    .returning(
                        MCPState.ciphertext,
                        MCPState.expires_at,
                        func.clock_timestamp().label("now"),
                    )
                )
            ).one_or_none()
            if row is None:
                return None
            record = self._read(name, digest, row.ciphertext, row.expires_at)
            if record["owner"] != owner:
                raise ApprovalNotOwned
            expired = row.expires_at is None or row.expires_at <= row.now
        if expired:
            raise ApprovalExpired
        return record
