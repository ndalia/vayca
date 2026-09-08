"""Add the tenant-scoped graph, people, sharing, and signal foundation."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import (
    DomainEvent,
    FriendRequest,
    GraphDimension,
    GraphEntity,
    GraphEntityType,
    GraphRelationship,
    GraphRelationshipType,
    Invitation,
    Person,
    ShareGrant,
    Signal,
    SignalType,
    TripAccess,
    TripLineage,
    TripPerson,
    TripSave,
    UserPersonLink,
)

revision = "0013_social_travel_foundation"
down_revision = "0012_recommendation_provenance"
branch_labels = None
depends_on = None

_MODELS = (
    GraphEntityType,
    GraphRelationshipType,
    GraphDimension,
    GraphEntity,
    Person,
    UserPersonLink,
    TripPerson,
    ShareGrant,
    Invitation,
    TripAccess,
    TripLineage,
    TripSave,
    FriendRequest,
    SignalType,
    GraphRelationship,
    Signal,
    DomainEvent,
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
            raise RuntimeError(f"{model.__tablename__} contains social foundation data")
    for model in reversed(_MODELS):
        if model.__tablename__ in tables:
            model.__table__.drop(bind)
