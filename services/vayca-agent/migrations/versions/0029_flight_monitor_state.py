"""Keep the current flight state separate from replayable observations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import JSONB

revision = "0029_flight_monitor_state"
down_revision = "0028_preserved_itinerary_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {item["name"] for item in inspect(bind).get_columns("monitoring_subscriptions")}
    additions = (
        ("last_state_fingerprint", sa.String(length=300), {"nullable": True}),
        ("last_state_payload", JSONB(), {"nullable": True}),
        ("last_state_observed_at", sa.DateTime(timezone=True), {"nullable": True}),
        ("last_state_sequence", sa.Integer(), {"nullable": False, "server_default": "0"}),
    )
    for name, column_type, kwargs in additions:
        if name not in columns:
            op.add_column("monitoring_subscriptions", sa.Column(name, column_type, **kwargs))
    constraints = {
        item["name"] for item in inspect(bind).get_unique_constraints("monitoring_observations")
    }
    if "uq_monitoring_observations_fingerprint" in constraints:
        op.drop_constraint(
            "uq_monitoring_observations_fingerprint", "monitoring_observations", type_="unique"
        )


def downgrade() -> None:
    bind = op.get_bind()
    constraints = {
        item["name"] for item in inspect(bind).get_unique_constraints("monitoring_observations")
    }
    if "uq_monitoring_observations_fingerprint" not in constraints:
        op.create_unique_constraint(
            "uq_monitoring_observations_fingerprint",
            "monitoring_observations",
            ["tenant_id", "subscription_id", "fingerprint"],
        )
    columns = {item["name"] for item in inspect(bind).get_columns("monitoring_subscriptions")}
    for name in (
        "last_state_sequence",
        "last_state_observed_at",
        "last_state_payload",
        "last_state_fingerprint",
    ):
        if name in columns:
            op.drop_column("monitoring_subscriptions", name)
