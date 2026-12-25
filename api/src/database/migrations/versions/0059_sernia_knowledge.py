"""Private knowledge documents, reviewable revisions and reported observations."""

import sqlalchemy as sa
from alembic import op

revision = "0059_sernia_knowledge"
down_revision = "0058_escalation_staff_sms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_documents",
        sa.Column("slug", sa.String(300), primary_key=True),
        sa.Column("published_revision_id", sa.String(32), unique=True),
    )
    op.create_table(
        "knowledge_revisions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "slug",
            sa.String(300),
            sa.ForeignKey("knowledge_documents.slug"),
            nullable=False,
            index=True,
        ),
        sa.Column("base_revision_id", sa.String(32)),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("description", sa.String(2048), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("origin", sa.String(24), nullable=False),
        sa.Column("actor", sa.String(240), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("reviewed_by", sa.String(240)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("discarded_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("kind IN ('instruction','playbook','reference')", name="kind"),
        sa.CheckConstraint("visibility IN ('team','private')", name="visibility"),
        sa.CheckConstraint("published_at IS NULL OR discarded_at IS NULL", name="decision"),
    )
    op.create_table(
        "knowledge_observations",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("subject", sa.String(200), nullable=False, index=True),
        sa.Column("category", sa.String(80), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("source_type", sa.String(24), nullable=False),
        sa.Column("source_id", sa.String(200), nullable=False),
        sa.Column("actor", sa.String(240), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "supersedes_id", sa.String(32), sa.ForeignKey("knowledge_observations.id"), unique=True
        ),
        sa.UniqueConstraint("source_type", "source_id", "subject", "category"),
    )


def downgrade() -> None:
    op.drop_table("knowledge_observations")
    op.drop_table("knowledge_revisions")
    op.drop_table("knowledge_documents")
