"""Separate webhook receipts from durable processing state."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import InboundWork

revision = "0006_inbound_work"
down_revision = "0005_outbound_deliveries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    InboundWork.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("inbound_work"):
        return
    if bind.execute(text("SELECT 1 FROM inbound_work LIMIT 1")).first():
        raise RuntimeError("Inbox records exist; archive/restore requires an approved plan")
    InboundWork.__table__.drop(bind)
