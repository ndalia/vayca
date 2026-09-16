"""Allow explicitly preserved itinerary capabilities until owner revocation."""

import sqlalchemy as sa
from alembic import op

revision = "0028_preserved_itinerary_links"
down_revision = "0027_lab_accounts_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("share_grants", "trip_access_sessions"):
        op.alter_column(
            table, "expires_at", existing_type=sa.DateTime(timezone=True), nullable=True
        )


def downgrade() -> None:
    for table in ("share_grants", "trip_access_sessions"):
        op.execute(
            sa.text(f"UPDATE {table} SET expires_at = CURRENT_TIMESTAMP WHERE expires_at IS NULL")
        )
        op.alter_column(
            table, "expires_at", existing_type=sa.DateTime(timezone=True), nullable=False
        )
