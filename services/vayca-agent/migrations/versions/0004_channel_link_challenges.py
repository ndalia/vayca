"""Add expiring phone-bound account linking challenges."""

from alembic import op

from vayca_agent.db.models import ChannelLinkChallenge

revision = "0004_channel_link_challenges"
down_revision = "0003_conversation_owner_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    ChannelLinkChallenge.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    ChannelLinkChallenge.__table__.drop(op.get_bind(), checkfirst=True)
