"""Durable photo batch membership; per-message checkpoints reuse inbound_work.result."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import PhotoBatch

revision = "0007_photo_batches"
down_revision = "0006_inbound_work"
branch_labels = None
depends_on = None


def upgrade() -> None:
    PhotoBatch.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("photo_batches"):
        return
    if bind.execute(text("SELECT 1 FROM photo_batches LIMIT 1")).first():
        raise RuntimeError("Photo batches exist; archive/restore requires an approved plan")
    PhotoBatch.__table__.drop(bind)
