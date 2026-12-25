"""Markdown document names are stable. A publication points at one exact immutable body."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from api.src.database.database import Base


def new_id() -> str:
    return uuid4().hex


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"

    slug: Mapped[str] = mapped_column(String(300), primary_key=True)
    # Both keys are checked in the read join. Avoid a circular FK at creation.
    published_revision_id: Mapped[str | None] = mapped_column(String(32), unique=True)


class KnowledgeRevision(Base):
    __tablename__ = "knowledge_revisions"
    __table_args__ = (
        CheckConstraint("kind IN ('instruction','playbook','reference')", name="kind"),
        CheckConstraint("visibility IN ('team','private')", name="visibility"),
        CheckConstraint("published_at IS NULL OR discarded_at IS NULL", name="decision"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(ForeignKey("knowledge_documents.slug"), index=True)
    base_revision_id: Mapped[str | None] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    visibility: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(240))
    description: Mapped[str] = mapped_column(String(2048))
    content: Mapped[str] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(24))
    actor: Mapped[str] = mapped_column(String(240))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    reviewed_by: Mapped[str | None] = mapped_column(String(240))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    discarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class KnowledgeObservation(Base):
    __tablename__ = "knowledge_observations"
    __table_args__ = (UniqueConstraint("source_type", "source_id", "subject", "category"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    subject: Mapped[str] = mapped_column(String(200), index=True)
    category: Mapped[str] = mapped_column(String(80))
    content: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(24))
    source_id: Mapped[str] = mapped_column(String(200))
    actor: Mapped[str] = mapped_column(String(240))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    supersedes_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_observations.id"), unique=True
    )
