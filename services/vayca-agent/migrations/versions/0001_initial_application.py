"""Create VAYCA application tables.

The declarative metadata is the single schema source for this initial
migration.  It contains no LangGraph checkpoint tables; those are owned by
``AsyncPostgresSaver.setup``.
"""

from collections.abc import Sequence

from alembic import op

from vayca_agent.db.models import Base

revision: str = "0001_initial_application"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    Base.metadata.create_all(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    Base.metadata.drop_all(op.get_bind(), checkfirst=True)
