"""Add immutable saved Lab scenario versions and run linkage."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, select
from sqlalchemy.dialects.postgresql import UUID as PGUUID

from vayca_agent.db.lab_scenarios import LabScenarioVersion

revision = "0031_lab_scenario_versions"
down_revision = "0030_monitoring_claim"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    LabScenarioVersion.__table__.create(bind, checkfirst=True)
    columns = {item["name"] for item in inspect(bind).get_columns("lab_runs")}
    if "scenario_version_id" not in columns:
        op.add_column(
            "lab_runs",
            sa.Column("scenario_version_id", PGUUID(as_uuid=True), nullable=True),
        )
    indexes = {item["name"] for item in inspect(bind).get_indexes("lab_runs")}
    if "ix_lab_runs_scenario_version" not in indexes:
        op.create_index("ix_lab_runs_scenario_version", "lab_runs", ["scenario_version_id"])
    foreign_keys = inspect(bind).get_foreign_keys("lab_runs")
    if not any(item.get("name") == "fk_lab_runs_scenario_version" for item in foreign_keys):
        op.create_foreign_key(
            "fk_lab_runs_scenario_version",
            "lab_runs",
            "lab_scenario_versions",
            ["scenario_version_id"],
            ["id"],
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if "lab_scenario_versions" in inspector.get_table_names():
        if bind.execute(select(LabScenarioVersion.id).limit(1)).first():
            raise RuntimeError("lab_scenario_versions contains Lab data; refusing downgrade")
    foreign_keys = inspector.get_foreign_keys("lab_runs")
    if any(item.get("name") == "fk_lab_runs_scenario_version" for item in foreign_keys):
        op.drop_constraint("fk_lab_runs_scenario_version", "lab_runs", type_="foreignkey")
    if "ix_lab_runs_scenario_version" in {
        item["name"] for item in inspector.get_indexes("lab_runs")
    }:
        op.drop_index("ix_lab_runs_scenario_version", table_name="lab_runs")
    columns = {item["name"] for item in inspector.get_columns("lab_runs")}
    if "scenario_version_id" in columns:
        op.drop_column("lab_runs", "scenario_version_id")
    if "lab_scenario_versions" in inspector.get_table_names():
        LabScenarioVersion.__table__.drop(bind, checkfirst=True)
