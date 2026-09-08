"""Add the tenant-scoped identity key required by step references."""

from alembic import op
from sqlalchemy import inspect

revision = "0011_agent_step_identity"
down_revision = "0010_agent_experience_store"
branch_labels = None
depends_on = None

_CONSTRAINT = "uq_agent_steps_tenant_id_id"


def upgrade() -> None:
    bind = op.get_bind()
    constraints = {item["name"] for item in inspect(bind).get_unique_constraints("agent_steps")}
    if _CONSTRAINT not in constraints:
        op.create_unique_constraint(_CONSTRAINT, "agent_steps", ["tenant_id", "id"])


def downgrade() -> None:
    bind = op.get_bind()
    constraints = {item["name"] for item in inspect(bind).get_unique_constraints("agent_steps")}
    if _CONSTRAINT in constraints:
        op.drop_constraint(_CONSTRAINT, "agent_steps", type_="unique")
