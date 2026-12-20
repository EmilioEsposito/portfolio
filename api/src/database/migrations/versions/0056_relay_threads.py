"""Link new outgoing Relay questions to their team chats."""

import sqlalchemy as sa
from alembic import op

revision = "0056_relay_threads"
down_revision = "0055_shared_showings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sernia_relay_threads",
        sa.Column("installation", sa.String(), primary_key=True),
        sa.Column("connection_id", sa.Uuid(), primary_key=True),
        sa.Column("thread_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(),
            sa.ForeignKey("agent_conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("reply", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("sernia_relay_threads")
