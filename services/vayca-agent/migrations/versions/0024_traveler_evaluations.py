"""Persist compact, tenant-scoped Agent Lab evaluation summaries."""

from alembic import op

from vayca_agent.db.models import AgentEvaluation, ImprovementCandidate

revision = "0024_traveler_evaluations"
down_revision = "0023_trip_access_session_mode"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    AgentEvaluation.__table__.create(bind, checkfirst=True)
    ImprovementCandidate.__table__.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    ImprovementCandidate.__table__.drop(bind, checkfirst=True)
    AgentEvaluation.__table__.drop(bind, checkfirst=True)
