"""Add tenant-scoped reservations for paid evaluation model calls."""

from alembic import op
from sqlalchemy import inspect, text

from vayca_agent.services.evaluation_budget import EvalBudgetReservation

revision = "0025_evaluation_budget"
down_revision = "0024_traveler_evaluations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    EvalBudgetReservation.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    if EvalBudgetReservation.__tablename__ not in inspect(bind).get_table_names():
        return
    if bind.execute(
        text(f"SELECT 1 FROM {EvalBudgetReservation.__tablename__} LIMIT 1")
    ).first():
        raise RuntimeError("evaluation_budget_reservations contains budget accounting data")
    EvalBudgetReservation.__table__.drop(bind)
