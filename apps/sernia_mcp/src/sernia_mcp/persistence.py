"""Boot-time storage hooks. The standalone service needs no database dependencies."""

from typing import Any, Protocol

from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.providers.clerk import ClerkProvider


class ApprovalNotOwned(Exception):
    """Only the person who requested the card may decide it."""


class ApprovalExpired(Exception):
    """The approval window has elapsed."""


class PendingApprovals(Protocol):
    async def put(self, pending_id: str, record: dict[str, Any], *, ttl: int) -> None: ...

    async def take(self, pending_id: str, *, kind: str, owner: str) -> dict[str, Any] | None:
        """Consume once. Raise ApprovalNotOwned without consuming, or ApprovalExpired."""
        ...


# Installed by the API host before creating providers, never by a tool or client request.
clerk_provider: type[ClerkProvider] | None = None
approval_store: PendingApprovals | None = None


def signing_key(*, base_url: str, client_secret: str) -> bytes:
    """Preserve the original FastMCP default and #512's separate production issuer."""
    from sernia_mcp.config import PRODUCTION_BASE_URL

    if not client_secret:
        raise ValueError("A Clerk OAuth client secret is required for persistent state")
    salt = "fastmcp-jwt-signing-key"
    if base_url.rstrip("/") == PRODUCTION_BASE_URL:
        salt += f":{PRODUCTION_BASE_URL}"
    return derive_jwt_key(high_entropy_material=client_secret, salt=salt)
