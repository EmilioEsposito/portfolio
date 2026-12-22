"""Track internal emergency texts separately from capped calls."""

import sqlalchemy as sa
from alembic import op

revision = "0058_escalation_staff_sms"
down_revision = "0057_merge_mcp_and_relay"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing suppressed calls remain terminal. No historical text is sent.
    op.add_column("escalation_deliveries", sa.Column("sms_key", sa.String(64)))
    op.add_column("escalation_deliveries", sa.Column("sms_state", sa.String()))
    op.add_column("escalation_deliveries", sa.Column("sms_attempts", sa.Integer()))
    op.add_column("escalation_deliveries", sa.Column("sms_message_id", sa.String()))
    op.create_index(
        "ix_escalation_deliveries_sms_key", "escalation_deliveries", ["sms_key"], unique=True
    )


def downgrade() -> None:
    op.drop_index("ix_escalation_deliveries_sms_key", table_name="escalation_deliveries")
    for field in ("sms_message_id", "sms_attempts", "sms_state", "sms_key"):
        op.drop_column("escalation_deliveries", field)
