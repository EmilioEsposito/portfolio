"""Schedule progress and send reservations survive worker restarts and approvals."""

import sqlalchemy as sa
from alembic import op

revision = "0060_scheduled_state"
down_revision = "0059_sernia_knowledge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scheduled_check_scans",
        sa.Column("conversation_id", sa.String(), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reply_at", sa.DateTime(timezone=True)),
        sa.Column("completed", sa.Boolean(), nullable=False),
        sa.Column("sources", sa.JSON()),
    )
    op.create_index(
        "ix_scheduled_scan_latest", "scheduled_check_scans", ["completed", "started_at"]
    )
    op.create_table(
        "scheduled_check_attempts",
        sa.Column("identity", sa.String(64), primary_key=True),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("destination", sa.String(), nullable=False),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("conversation_id", sa.String(), nullable=False),
        sa.Column("call_id", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_scheduled_attempt_call",
        "scheduled_check_attempts",
        ["conversation_id", "call_id"],
    )
    op.create_index(
        "ix_scheduled_attempt_state", "scheduled_check_attempts", ["state", "updated_at"]
    )


def downgrade() -> None:
    op.drop_table("scheduled_check_attempts")
    op.drop_table("scheduled_check_scans")
