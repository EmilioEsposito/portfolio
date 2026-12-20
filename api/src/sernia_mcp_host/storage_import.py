"""One-shot, read-only-source import of FastMCP 4.1.3 file state. See STORAGE.md."""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.oauth_proxy.models import (
    JTIMapping,
    ProxyDCRClient,
    RefreshTokenMetadata,
    UpstreamTokenSet,
)
from key_value.aio._utils.serialization import BasicSerializationAdapter
from key_value.aio.stores.filetree import (
    FileTreeV1CollectionSanitizationStrategy,
    FileTreeV1KeySanitizationStrategy,
)
from sernia_mcp.persistence import signing_key
from sqlalchemy import insert, select, text

from api.src.database.database import engine
from api.src.sernia_mcp_host.host import configured_hostname
from api.src.sernia_mcp_host.storage import OAuthStore
from api.src.sernia_mcp_host.storage_models import MCPState

# Never resurrect an in-flight login, authorization code or CSRF token.
_SESSION_MODELS = {
    "mcp-oauth-proxy-clients": (ProxyDCRClient, "client_id"),
    "mcp-jti-mappings": (JTIMapping, "jti"),
    "mcp-upstream-tokens": (UpstreamTokenSet, "upstream_token_id"),
    "mcp-refresh-tokens": (RefreshTokenMetadata, None),
}
_TEMPORARY = {"mcp-oauth-transactions", "mcp-authorization-codes", "mcp-consent-csrf-tokens"}


def _volume_rows(source_home: Path, store: OAuthStore, client_secret: str) -> list[dict[str, Any]]:
    """Validate a frozen snapshot and re-encrypt in memory. Do not follow stored path names."""
    signing = signing_key(base_url=store.issuer, client_secret=client_secret)
    key = derive_jwt_key(
        high_entropy_material=signing.decode(), salt="fastmcp-storage-encryption-key"
    )
    root = source_home / "oauth-proxy" / hashlib.sha256(key).hexdigest()[:12]
    if (
        source_home.is_symlink()
        or root.is_symlink()
        or root.parent.is_symlink()
        or not root.is_dir()
    ):
        raise ValueError("Missing or unsafe FastMCP key directory")
    cipher = Fernet(key)
    adapter = BasicSerializationAdapter()
    sanitize = FileTreeV1CollectionSanitizationStrategy(root)
    keys = FileTreeV1KeySanitizationStrategy(root)
    rows = []
    for metadata in root.iterdir():
        if metadata.is_symlink():
            raise ValueError("Unexpected symlink in OAuth state")
        if metadata.is_dir():
            if not (root / f"{metadata.name}-info.json").is_file():
                raise ValueError("Missing FastMCP collection metadata")
            continue
        if not metadata.name.endswith("-info.json") or not metadata.is_file():
            raise ValueError("Unexpected FastMCP storage format")
        info = json.loads(metadata.read_bytes())
        name = info["collection"]
        if info["version"] != 1 or name not in _SESSION_MODELS.keys() | _TEMPORARY:
            raise ValueError("Unknown FastMCP collection")
        directory = root / sanitize.sanitize(value=name)
        if directory.is_symlink() or metadata.name != f"{directory.name}-info.json":
            raise ValueError("FastMCP metadata and directory disagree")
        if name in _TEMPORARY:
            continue
        model, key_field = _SESSION_MODELS[name]
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file() or path.suffix != ".json":
                raise ValueError("Unexpected FastMCP entry")
            data = json.loads(path.read_bytes())
            if data["version"] != 1:
                raise ValueError("Unexpected FastMCP file version")
            entry = adapter.load_dict(data)
            if entry.is_expired:
                continue
            if entry.value.get("__encryption_version__") != 1:
                raise ValueError("Expected encrypted FastMCP file")
            if entry.expires_at is None and name != "mcp-oauth-proxy-clients":
                raise ValueError("Expected OAuth session expiry")
            encrypted = base64.b64decode(entry.value["__encrypted_data__"], validate=True)
            value = json.loads(cipher.decrypt(encrypted))
            model.model_validate(value)
            # FileTree rewrites punctuation in IDs. Recover the original key
            # from the authenticated payload, and validate its filename too.
            # Refresh lookups are already keyed by their SHA-256 hex digest.
            if key_field is not None:
                lookup = value[key_field]
                if not lookup or keys.sanitize(value=lookup) != path.stem:
                    raise ValueError("OAuth lookup does not match its file")
            else:
                lookup = path.stem
                if not re.fullmatch(r"[0-9a-f]{64}", lookup):
                    raise ValueError("Unexpected refresh lookup key")
            entry.value = value
            rows.append(store.entry_row(name, lookup, entry))
    if not rows:
        raise ValueError("No live OAuth sessions or registrations to migrate")
    return rows


async def import_volume(
    *, source_home: Path, base_url: str, client_secret: str, apply: bool = False
) -> dict[str, int]:
    """Preflight by default. Refuse to merge into a used issuer or overwrite a concurrent write."""
    store = OAuthStore(base_url=base_url, client_secret=client_secret)
    rows = await asyncio.to_thread(_volume_rows, source_home, store, client_secret)
    async with engine.begin() as connection:
        if apply:
            await connection.execute(
                text("LOCK TABLE sernia_mcp_state IN SHARE ROW EXCLUSIVE MODE NOWAIT")
            )
        existing = await connection.scalar(
            select(MCPState.issuer).where(MCPState.issuer == store.issuer).limit(1)
        )
        if existing is not None:
            raise ValueError("Issuer already has state in the destination database")
        if apply:
            await connection.execute(insert(MCPState.__table__), rows)
    return dict(Counter(row["collection"] for row in rows))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issuer", required=True, help="Exact origin configured on the source")
    parser.add_argument("--target-host", required=True, help="Expected API database host")
    parser.add_argument("--apply", action="store_true", help="Write into an empty issuer partition")
    args = parser.parse_args()
    if args.issuer != os.environ.get("SERNIA_MCP_BASE_URL") or args.target_host != engine.url.host:
        parser.error("The configured source origin or database host does not match")
    try:
        if not configured_hostname(os.environ):
            parser.error("Set the destination MCP host in the one-shot job")
        counts = asyncio.run(
            import_volume(
                source_home=Path(os.environ["FASTMCP_HOME"]),
                base_url=args.issuer,
                client_secret=os.environ["FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET"],
                apply=args.apply,
            )
        )
    except Exception as error:
        # Parse errors can contain original payloads. Paths can contain OAuth lookup keys.
        raise SystemExit(f"Import failed ({type(error).__name__}). Check STORAGE.md.") from None
    print("Imported" if args.apply else "Dry run", json.dumps(counts, sort_keys=True))


if __name__ == "__main__":
    main()
