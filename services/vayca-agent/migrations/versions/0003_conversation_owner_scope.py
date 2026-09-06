"""Scope external conversations by owner. Requires operator approval before live apply."""

from alembic import op
from sqlalchemy import text

revision = "0003_conversation_owner_scope"
down_revision = "0002_trip_travelers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("uq_conversations_external_thread", "conversations", type_="unique")
    op.create_unique_constraint(
        "uq_conversations_external_thread",
        "conversations",
        ["tenant_id", "provider", "channel", "owner_user_id", "external_thread_id"],
    )


def downgrade() -> None:
    # Never delete or merge private conversations to make a rollback fit.
    collision = (
        op.get_bind()
        .execute(
            text(
                "SELECT 1 FROM conversations WHERE external_thread_id IS NOT NULL "
                "GROUP BY tenant_id, provider, channel, external_thread_id "
                "HAVING count(*) > 1 LIMIT 1"
            )
        )
        .first()
    )
    if collision:
        raise RuntimeError("Owner-scoped conversations collide; restore a reviewed backup instead")
    op.drop_constraint("uq_conversations_external_thread", "conversations", type_="unique")
    op.create_unique_constraint(
        "uq_conversations_external_thread",
        "conversations",
        ["tenant_id", "provider", "channel", "external_thread_id"],
    )
