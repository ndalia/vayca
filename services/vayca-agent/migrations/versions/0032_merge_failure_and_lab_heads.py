"""Merge the failure and Lab scenario migration heads."""

revision = "0032_merge_failure_and_lab_heads"
down_revision = ("0031_agent_failures", "0031_lab_scenario_versions")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
