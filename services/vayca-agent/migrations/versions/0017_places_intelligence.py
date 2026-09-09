"""Add canonical places, provider identities, evidence, and score versions."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import (
    PlaceEvidenceRecord,
    PlaceExternalIdentity,
    PlaceRecord,
    PlaceScoreRecord,
)

revision = "0017_places_intelligence"
down_revision = "0016_tenant_composite_keys"
branch_labels = None
depends_on = None

_MODELS = (PlaceRecord, PlaceExternalIdentity, PlaceEvidenceRecord, PlaceScoreRecord)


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
            raise RuntimeError(f"{model.__tablename__} contains place intelligence data")
    for model in reversed(_MODELS):
        if model.__tablename__ in tables:
            model.__table__.drop(bind)
