"""Add replay-safe due-job claims to flight monitoring subscriptions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision = "0030_monitoring_claim"
down_revision = "0029_flight_monitor_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {item["name"] for item in inspect(bind).get_columns("monitoring_subscriptions")}
    additions = (
        ("monitor_claim_token", PGUUID(as_uuid=True), {"nullable": True}),
        ("monitor_lease_expires_at", sa.DateTime(timezone=True), {"nullable": True}),
    )
    for name, column_type, kwargs in additions:
        if name not in columns:
            op.add_column("monitoring_subscriptions", sa.Column(name, column_type, **kwargs))


def downgrade() -> None:
    bind = op.get_bind()
    columns = {item["name"] for item in inspect(bind).get_columns("monitoring_subscriptions")}
    for name in ("monitor_lease_expires_at", "monitor_claim_token"):
        if name in columns:
            op.drop_column("monitoring_subscriptions", name)
