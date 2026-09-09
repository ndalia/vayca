"""Link recommendation candidates to canonical VAYCA places."""

from alembic import op
from sqlalchemy import Column, inspect
from sqlalchemy.dialects.postgresql import UUID

revision = "0018_recommendation_canonical_place"
down_revision = "0017_places_intelligence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {item["name"] for item in inspect(bind).get_columns("recommendation_candidates")}
    if "canonical_place_id" not in columns:
        op.add_column(
            "recommendation_candidates",
            Column("canonical_place_id", UUID(as_uuid=True), nullable=True),
        )
    constraints = {
        item["name"] for item in inspect(bind).get_foreign_keys("recommendation_candidates")
    }
    if "fk_recommendation_candidates_place_tenant" not in constraints:
        op.create_foreign_key(
            "fk_recommendation_candidates_place_tenant",
            "recommendation_candidates",
            "places",
            ["tenant_id", "canonical_place_id"],
            ["tenant_id", "id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    constraints = {
        item["name"] for item in inspect(bind).get_foreign_keys("recommendation_candidates")
    }
    if "fk_recommendation_candidates_place_tenant" in constraints:
        op.drop_constraint(
            "fk_recommendation_candidates_place_tenant",
            "recommendation_candidates",
            type_="foreignkey",
        )
    columns = {item["name"] for item in inspect(bind).get_columns("recommendation_candidates")}
    if "canonical_place_id" in columns:
        op.drop_column("recommendation_candidates", "canonical_place_id")
