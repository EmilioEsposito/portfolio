"""Store encrypted issuer-scoped OAuth entries and single-use MCP cards."""

import sqlalchemy as sa
from alembic import op

revision = "0056_sernia_mcp_state"
down_revision = "0055_shared_showings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sernia_mcp_state",
        sa.Column("issuer", sa.String(), primary_key=True),
        sa.Column("collection", sa.String(), primary_key=True),
        sa.Column("key_digest", sa.LargeBinary(), primary_key=True),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_sernia_mcp_state_expiry", "sernia_mcp_state", ["issuer", "expires_at"])


def downgrade() -> None:
    op.drop_table("sernia_mcp_state")
