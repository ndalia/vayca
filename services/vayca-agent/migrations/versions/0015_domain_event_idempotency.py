"""Make domain-event writes safe to replay."""

from alembic import op
from sqlalchemy import Column, String, inspect

revision = "0015_domain_event_idempotency"
down_revision = "0014_social_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {item["name"] for item in inspect(bind).get_columns("domain_events")}
    if "idempotency_key" not in columns:
        op.add_column(
            "domain_events", Column("idempotency_key", String(300), nullable=True)
        )
    constraints = {
        item["name"] for item in inspect(bind).get_unique_constraints("domain_events")
    }
    if "uq_domain_events_idempotency" not in constraints:
        op.create_unique_constraint(
            "uq_domain_events_idempotency", "domain_events", ["tenant_id", "idempotency_key"]
        )


def downgrade() -> None:
    bind = op.get_bind()
    if "uq_domain_events_idempotency" in {
        item["name"] for item in inspect(bind).get_unique_constraints("domain_events")
    }:
        op.drop_constraint("uq_domain_events_idempotency", "domain_events", type_="unique")
    if "idempotency_key" in {
        item["name"] for item in inspect(bind).get_columns("domain_events")
    }:
        op.drop_column("domain_events", "idempotency_key")
