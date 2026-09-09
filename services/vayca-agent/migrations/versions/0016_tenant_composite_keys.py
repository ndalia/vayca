"""Support tenant-scoped composite foreign keys for social graph tables."""

from alembic import op
from sqlalchemy import inspect

revision = "0016_tenant_composite_keys"
down_revision = "0015_domain_event_idempotency"
branch_labels = None
depends_on = None

_CONSTRAINTS = (
    ("graph_entity_types", "uq_graph_entity_types_tenant_id_id"),
    ("graph_entities", "uq_graph_entities_tenant_id_id"),
    ("graph_relationship_types", "uq_graph_relationship_types_tenant_id_id"),
    ("graph_dimensions", "uq_graph_dimensions_tenant_id_id"),
    ("people", "uq_people_tenant_id_id"),
    ("share_grants", "uq_share_grants_tenant_id_id"),
    ("signal_types", "uq_signal_types_tenant_id_id"),
)


def upgrade() -> None:
    bind = op.get_bind()
    for table, name in _CONSTRAINTS:
        if name not in {item["name"] for item in inspect(bind).get_unique_constraints(table)}:
            op.create_unique_constraint(name, table, ["tenant_id", "id"])


def downgrade() -> None:
    bind = op.get_bind()
    for table, name in reversed(_CONSTRAINTS):
        if name in {item["name"] for item in inspect(bind).get_unique_constraints(table)}:
            op.drop_constraint(name, table, type_="unique")
