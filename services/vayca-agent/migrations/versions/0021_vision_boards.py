"""Add private, undated vision boards and saved inspiration items."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import VisionBoard, VisionBoardItem

revision = "0021_vision_boards"
down_revision = "0020_places_provider_budgets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    VisionBoard.__table__.create(bind, checkfirst=True)
    VisionBoardItem.__table__.create(bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    for model in (VisionBoardItem, VisionBoard):
        if (
            model.__tablename__ in tables
            and bind.execute(text(f"SELECT 1 FROM {model.__tablename__} LIMIT 1")).first()
        ):
            raise RuntimeError(f"{model.__tablename__} contains vision board data")
    for model in (VisionBoardItem, VisionBoard):
        if model.__tablename__ in tables:
            model.__table__.drop(bind)
