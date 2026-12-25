"""Locate native Sernia transcripts without importing existing histories."""

import sqlalchemy as sa
from alembic import op

revision = "0061_sernia_transcripts"
down_revision = "0060_scheduled_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The harness owns sernia_conv_* and creates them on first save. No
    # rewriting, downloading or reclassifying older, potentially active rows.
    op.add_column("agent_conversations", sa.Column("transcript_id", sa.String(32)))
    op.add_column("agent_conversations", sa.Column("search_text", sa.Text()))
    op.add_column("agent_conversations", sa.Column("initiator_id", sa.String()))


def downgrade() -> None:
    # Dropping the locator after new conversations exist would strand them.
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT FROM agent_conversations WHERE transcript_id IS NOT NULL)")
    ):
        raise RuntimeError("Sernia transcripts are in use. Preserve their locators.")
    for name in ("initiator_id", "search_text", "transcript_id"):
        op.drop_column("agent_conversations", name)
