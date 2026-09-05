"""Add evidence-bound travelers and flight assignments."""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import inspect

from vayca_agent.db.models import TripItemTraveler, TripTraveler

revision: str = "0002_trip_travelers"
down_revision: str | None = "0001_initial_application"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    unique_names = {
        item.get("name") for item in inspector.get_unique_constraints("trip_items")
    }
    if "uq_trip_items_tenant_trip_id" not in unique_names:
        op.create_unique_constraint(
            "uq_trip_items_tenant_trip_id",
            "trip_items",
            ["tenant_id", "trip_id", "id"],
        )
    tables = set(inspector.get_table_names())
    if TripTraveler.__tablename__ not in tables:
        TripTraveler.__table__.create(bind)
    if TripItemTraveler.__tablename__ not in tables:
        TripItemTraveler.__table__.create(bind)


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if TripItemTraveler.__tablename__ in tables:
        TripItemTraveler.__table__.drop(bind)
    if TripTraveler.__tablename__ in tables:
        TripTraveler.__table__.drop(bind)
    unique_names = {
        item.get("name") for item in inspect(bind).get_unique_constraints("trip_items")
    }
    if "uq_trip_items_tenant_trip_id" in unique_names:
        op.drop_constraint("uq_trip_items_tenant_trip_id", "trip_items", type_="unique")
