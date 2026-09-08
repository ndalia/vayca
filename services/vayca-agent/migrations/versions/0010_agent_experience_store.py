"""Persist provider-independent agent runs and learning signals."""

from alembic import op

from vayca_agent.db.models import AgentRun, AgentStep, ModelCall, UserFeedback

revision = "0010_agent_experience_store"
down_revision = "0009_worker_heartbeats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    for model in (AgentRun, AgentStep, ModelCall, UserFeedback):
        model.__table__.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    # Experience records are historical evidence; never silently remove them.
    from sqlalchemy import inspect, text

    tables = inspect(bind).get_table_names()
    for model in (UserFeedback, ModelCall, AgentStep, AgentRun):
        if model.__tablename__ in tables and bind.execute(
            text(f"SELECT 1 FROM {model.__tablename__} LIMIT 1")
        ).first():
            raise RuntimeError("Agent experience records exist; archive them before downgrade")
    for model in (UserFeedback, ModelCall, AgentStep, AgentRun):
        if model.__tablename__ in tables:
            model.__table__.drop(bind)
