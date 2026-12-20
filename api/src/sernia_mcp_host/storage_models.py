"""Issuer-scoped encrypted state for the integrated MCP server."""

from datetime import datetime

from sqlalchemy import DateTime, Index
from sqlalchemy.orm import Mapped, mapped_column

from api.src.database.database import Base


class MCPState(Base):
    __tablename__ = "sernia_mcp_state"
    __table_args__ = (Index("ix_sernia_mcp_state_expiry", "issuer", "expires_at"),)

    issuer: Mapped[str] = mapped_column(primary_key=True)
    collection: Mapped[str] = mapped_column(primary_key=True)
    key_digest: Mapped[bytes] = mapped_column(primary_key=True)
    ciphertext: Mapped[bytes]
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
