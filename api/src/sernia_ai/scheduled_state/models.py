"""Durable progress and independent delivery holds for scheduled checks."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from api.src.database.database import Base


class ScheduledScan(Base):
    """One complete set of provider reads. A pause leaves the row unpublished."""

    __tablename__ = "scheduled_check_scans"
    __table_args__ = (Index("ix_scheduled_scan_latest", "completed", "started_at"),)

    conversation_id: Mapped[str] = mapped_column(String, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reply_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed: Mapped[bool] = mapped_column(Boolean)
    # Set only by the private importer on its seed row. Lists the sources
    # required for a complete scan and the specific inboxes they belong to.
    sources: Mapped[dict | None] = mapped_column(JSON)


class ScheduledAttempt(Base):
    """Last attempt for one stable purpose, separate from editable conversation history."""

    __tablename__ = "scheduled_check_attempts"
    __table_args__ = (
        Index("ix_scheduled_attempt_call", "conversation_id", "call_id"),
        Index("ix_scheduled_attempt_state", "state", "updated_at"),
    )

    identity: Mapped[str] = mapped_column(String(64), primary_key=True)
    channel: Mapped[str] = mapped_column(String)
    destination: Mapped[str] = mapped_column(String)
    purpose: Mapped[str] = mapped_column(String)
    conversation_id: Mapped[str] = mapped_column(String)
    call_id: Mapped[str] = mapped_column(String)
    state: Mapped[str] = mapped_column(String)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ScheduledDraft(Base):
    """Only this exact Gmail version can be replaced without human review."""

    __tablename__ = "scheduled_check_drafts"

    mailbox: Mapped[str] = mapped_column(String, primary_key=True)
    draft_id: Mapped[str] = mapped_column(String, primary_key=True)
    message_id: Mapped[str] = mapped_column(String)
