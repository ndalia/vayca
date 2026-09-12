"""Add revocable browser sessions for claimed itinerary access."""

from alembic import op
from sqlalchemy import inspect

from vayca_agent.db.models import TripAccessSession

revision = "0022_trip_access_sessions"
down_revision = "0021_vision_boards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "uq_trip_access_tenant_id_id" not in {
        item["name"] for item in inspect(bind).get_unique_constraints("trip_access")
    }:
        op.create_unique_constraint(
            "uq_trip_access_tenant_id_id", "trip_access", ["tenant_id", "id"]
        )
    TripAccessSession.__table__.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    TripAccessSession.__table__.drop(bind, checkfirst=True)
    if "uq_trip_access_tenant_id_id" in {
        item["name"] for item in inspect(bind).get_unique_constraints("trip_access")
    }:
        op.drop_constraint("uq_trip_access_tenant_id_id", "trip_access", type_="unique")
