"""Add redacted agent failure occurrences for the repair loop."""

from alembic import op
from sqlalchemy import inspect, select

from vayca_agent.db.models import AgentFailure

revision = "0031_agent_failures"
down_revision = "0030_monitoring_claim"
branch_labels = None
depends_on = None


def upgrade() -> None:
    AgentFailure.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    if "agent_failures" not in inspect(bind).get_table_names():
        return
    if bind.execute(select(AgentFailure.id).limit(1)).first():
        raise RuntimeError("agent_failures contains failure evidence; refusing downgrade")
    AgentFailure.__table__.drop(bind, checkfirst=True)
