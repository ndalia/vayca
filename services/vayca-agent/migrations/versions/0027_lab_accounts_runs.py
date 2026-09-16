"""Add Lab-only accounts, revocable sessions, and durable hosted runs."""

from alembic import op
from sqlalchemy import inspect, select

from vayca_agent.db.lab_accounts import (
    LabLoginAttempt,
    LabLoginSession,
    LabMember,
    LabPasswordChallenge,
    LabWorkspace,
)
from vayca_agent.db.lab_runs import LabRun

revision = "0027_lab_accounts_runs"
down_revision = "0026_shared_context"
branch_labels = None
depends_on = None

TABLES = (LabWorkspace, LabMember, LabLoginSession, LabPasswordChallenge, LabLoginAttempt, LabRun)


def upgrade() -> None:
    for model in TABLES:
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    for model in TABLES:
        if model.__tablename__ in existing and bind.execute(select(model.id).limit(1)).first():
            raise RuntimeError(f"{model.__tablename__} contains Lab data; refusing downgrade")
    for model in reversed(TABLES):
        model.__table__.drop(bind, checkfirst=True)
