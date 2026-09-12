"""Add revocable browser sessions for claimed itinerary access."""

from alembic import op
from sqlalchemy import Column, String, inspect

from vayca_agent.db.models import TripAccessSession

revision = "0022_trip_access_sessions"
down_revision = "0021_vision_boards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "idempotency_key" not in {item["name"] for item in inspect(bind).get_columns("invitations")}:
        op.add_column("invitations", Column("idempotency_key", String(300), nullable=True))
    if "uq_invitations_delivery_idempotency" not in {
        item["name"] for item in inspect(bind).get_unique_constraints("invitations")
    }:
        op.create_unique_constraint(
            "uq_invitations_delivery_idempotency", "invitations", ["tenant_id", "idempotency_key"]
        )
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
    if "uq_invitations_delivery_idempotency" in {
        item["name"] for item in inspect(bind).get_unique_constraints("invitations")
    }:
        op.drop_constraint("uq_invitations_delivery_idempotency", "invitations", type_="unique")
    if "idempotency_key" in {item["name"] for item in inspect(bind).get_columns("invitations")}:
        op.drop_column("invitations", "idempotency_key")
