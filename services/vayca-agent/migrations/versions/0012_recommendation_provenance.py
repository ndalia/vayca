"""Persist recommendation requests, candidates, explanations, and events."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import (
    RecommendationCandidateRecord,
    RecommendationEventRecord,
    RecommendationFeatureRecord,
    RecommendationRequestRecord,
)

revision = "0012_recommendation_provenance"
down_revision = "0011_agent_step_identity"
branch_labels = None
depends_on = None

_MODELS = (
    RecommendationRequestRecord,
    RecommendationCandidateRecord,
    RecommendationFeatureRecord,
    RecommendationEventRecord,
)


def upgrade() -> None:
    bind = op.get_bind()
    for model in _MODELS:
        model.__table__.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    tables = inspect(bind).get_table_names()
    for model in reversed(_MODELS):
        if (
            model.__tablename__ in tables
            and bind.execute(text(f"SELECT 1 FROM {model.__tablename__} LIMIT 1")).first()
        ):
            raise RuntimeError("Recommendation provenance exists; archive it before downgrade")
    for model in reversed(_MODELS):
        if model.__tablename__ in tables:
            model.__table__.drop(bind)
