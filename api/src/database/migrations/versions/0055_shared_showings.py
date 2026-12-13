"""Keep one calendar slot per showing and record each party's requested homes."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "0055_shared_showings"
down_revision = "0054_zillow_lead_archives"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table, name, default in [
        ("rental_listings", "show_with", "{}"),
        ("rental_listings", "resident_policy", "{}"),
        ("showings", "stops", "{}"),
        ("showing_attendees", "requested_units", "[]"),
    ]:
        op.add_column(
            table,
            sa.Column(name, JSONB(), nullable=False, server_default=sa.text(f"'{default}'::jsonb")),
        )
    op.add_column("showing_notices", sa.Column("resident_unit", sa.String(), nullable=True))
    op.add_column("showing_notices", sa.Column("booking_owner", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE showing_attendees SET requested_units=jsonb_build_array(s.unit) FROM showings s WHERE s.id=showing_attendees.showing_id"
    )
    op.execute(
        "UPDATE showing_notices SET resident_unit=s.unit FROM showings s WHERE s.id=showing_notices.showing_id AND kind LIKE 'resident_%'"
    )


def downgrade() -> None:
    op.drop_column("showing_notices", "booking_owner")
    op.drop_column("showing_notices", "resident_unit")
    op.drop_column("showing_attendees", "requested_units")
    op.drop_column("showings", "stops")
    op.drop_column("rental_listings", "resident_policy")
    op.drop_column("rental_listings", "show_with")
