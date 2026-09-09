"""Record tenant-scoped completed worker polls for readiness."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0009_worker_heartbeats"
down_revision = "0008_inbound_source_identity"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("worker_heartbeats"):
        op.create_table(
            "worker_heartbeats",
            sa.Column(
                "tenant_id",
                UUID(as_uuid=True),
                sa.ForeignKey("tenants.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("role", sa.String(16), primary_key=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("role IN ('inbox','delivery','monitor')"),
        )


def downgrade():
    bind = op.get_bind()
    if sa.inspect(bind).has_table("worker_heartbeats"):
        op.drop_table("worker_heartbeats")
