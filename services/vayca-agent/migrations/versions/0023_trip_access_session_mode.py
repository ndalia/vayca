"""Persist the requested mode for revocable itinerary sessions."""

from alembic import op
from sqlalchemy import Column, String, inspect

revision = "0023_trip_access_session_mode"
down_revision = "0022_trip_access_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "access_mode" not in {
        item["name"] for item in inspect(bind).get_columns("trip_access_sessions")
    }:
        op.add_column(
            "trip_access_sessions",
            Column("access_mode", String(16), nullable=False, server_default="view"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "access_mode" in {
        item["name"] for item in inspect(bind).get_columns("trip_access_sessions")
    }:
        op.drop_column("trip_access_sessions", "access_mode")
