"""Add durable graph identity and person ownership constraints."""

from alembic import op
from sqlalchemy import Column, String, inspect, text
from sqlalchemy.dialects.postgresql import UUID

revision = "0014_social_hardening"
down_revision = "0013_social_travel_foundation"
branch_labels = None
depends_on = None


def _add_column(table: str, column: Column) -> bool:
    bind = op.get_bind()
    if column.name not in {item["name"] for item in inspect(bind).get_columns(table)}:
        op.add_column(table, column)
        return True
    return False


def upgrade() -> None:
    bind = op.get_bind()
    added = _add_column(
        "graph_relationships", Column("dedupe_key", String(64), nullable=True)
    )
    if added:
        bind.execute(text("UPDATE graph_relationships SET dedupe_key = md5(id::text)"))
        op.alter_column("graph_relationships", "dedupe_key", nullable=False)
    unique_names = {
        item["name"] for item in inspect(bind).get_unique_constraints("graph_relationships")
    }
    if "uq_graph_relationships_dedupe" not in unique_names:
        op.create_unique_constraint(
            "uq_graph_relationships_dedupe", "graph_relationships", ["tenant_id", "dedupe_key"]
        )

    if _add_column("people", Column("created_by_user_id", UUID(as_uuid=True), nullable=True)):
        op.create_foreign_key(
            "fk_people_creator_tenant",
            "people",
            "users",
            ["tenant_id", "created_by_user_id"],
            ["tenant_id", "id"],
            ondelete="SET NULL",
        )
    if _add_column("trip_access", Column("granted_by_user_id", UUID(as_uuid=True), nullable=True)):
        op.create_foreign_key(
            "fk_trip_access_granter_tenant",
            "trip_access",
            "users",
            ["tenant_id", "granted_by_user_id"],
            ["tenant_id", "id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    constraints = {
        table: {item["name"] for item in inspector.get_foreign_keys(table)}
        for table in ("people", "trip_access")
    }
    if "fk_trip_access_granter_tenant" in constraints["trip_access"]:
        op.drop_constraint("fk_trip_access_granter_tenant", "trip_access", type_="foreignkey")
    if "fk_people_creator_tenant" in constraints["people"]:
        op.drop_constraint("fk_people_creator_tenant", "people", type_="foreignkey")
    if "uq_graph_relationships_dedupe" in {
        item["name"] for item in inspector.get_unique_constraints("graph_relationships")
    }:
        op.drop_constraint("uq_graph_relationships_dedupe", "graph_relationships", type_="unique")
    for table, column in (
        ("trip_access", "granted_by_user_id"),
        ("people", "created_by_user_id"),
        ("graph_relationships", "dedupe_key"),
    ):
        if column in {item["name"] for item in inspector.get_columns(table)}:
            op.drop_column(table, column)
