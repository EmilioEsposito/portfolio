"""Archive a shared lead thread through its latest agent run."""

import sqlalchemy as sa
from alembic import op

revision = "0054_zillow_lead_archives"
down_revision = "0053_lead_contact_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "zillow_lead_archives",
        sa.Column(
            "conversation_id",
            sa.String(),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "archived_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("zillow_lead_archives")
