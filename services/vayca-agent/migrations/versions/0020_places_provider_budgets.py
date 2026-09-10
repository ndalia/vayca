"""Add durable per-user/day place provider budget reservations."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.db.models import PlaceProviderBudgetRecord

revision = "0020_places_provider_budgets"
down_revision = "0019_places_corpus"
branch_labels = None
depends_on = None


def upgrade() -> None:
    PlaceProviderBudgetRecord.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    if "place_provider_budgets" not in inspect(bind).get_table_names():
        return
    if bind.execute(text("SELECT 1 FROM place_provider_budgets LIMIT 1")).first():
        raise RuntimeError("place_provider_budgets contains provider usage data")
    PlaceProviderBudgetRecord.__table__.drop(bind)
