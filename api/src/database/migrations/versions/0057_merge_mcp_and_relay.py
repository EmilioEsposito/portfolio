"""Join the independently deployed Relay and MCP schema histories."""

revision = "0057_merge_mcp_and_relay"
down_revision = ("0056_relay_threads", "0056_sernia_mcp_state")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
