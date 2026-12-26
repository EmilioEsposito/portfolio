"""Keep provider version IDs for drafts written by scheduled checks."""

import sqlalchemy as sa
from alembic import op

revision = "0062_scheduled_drafts"
down_revision = "0061_sernia_transcripts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scheduled_check_drafts",
        sa.Column("mailbox", sa.String(), primary_key=True),
        sa.Column("draft_id", sa.String(), primary_key=True),
        sa.Column("message_id", sa.String(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("scheduled_check_drafts")
