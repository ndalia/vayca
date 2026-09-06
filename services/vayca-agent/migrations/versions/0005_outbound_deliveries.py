"""Persist reply intents and delivery outcomes."""

from alembic import op

from vayca_agent.db.models import OutboundDelivery

revision = "0005_outbound_deliveries"
down_revision = "0004_channel_link_challenges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    OutboundDelivery.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    # Delivery evidence must not disappear in a routine rollback.
    bind = op.get_bind()
    from sqlalchemy import inspect, text

    if not inspect(bind).has_table("outbound_deliveries"):
        return
    if bind.execute(text("SELECT 1 FROM outbound_deliveries LIMIT 1")).first():
        raise RuntimeError("Delivery records exist; archive/restore requires an approved plan")
    OutboundDelivery.__table__.drop(bind)
