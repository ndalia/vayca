"""Bind provider receipt aliases to one owned source-message job."""

import hashlib
import json

from alembic import op
from sqlalchemy import Column, String, inspect, text
from sqlalchemy.dialects.postgresql import UUID

revision = "0008_inbound_source_identity"
down_revision = "0007_photo_batches"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "source_key" not in {column["name"] for column in inspect(bind).get_columns("inbound_work")}:
        op.add_column("inbound_work", Column("source_key", String(64)))
    if "work_id" not in {column["name"] for column in inspect(bind).get_columns("webhook_events")}:
        op.add_column("webhook_events", Column("work_id", UUID(as_uuid=True)))
    seen = set()
    for row in bind.execute(
        text("SELECT id, tenant_id, user_id, provider, envelope FROM inbound_work")
    ).mappings():
        if row["provider"] == "internal-photo-summary":
            continue
        envelope = row["envelope"]
        key = hashlib.sha256(
            json.dumps(
                [
                    row["provider"],
                    envelope["provider"],
                    envelope["channel"],
                    envelope["external_message_id"],
                ]
            ).encode()
        ).hexdigest()
        identity = (row["tenant_id"], row["user_id"], key)
        if identity in seen:
            raise RuntimeError(
                "Duplicate source jobs exist; review their outcomes before migration"
            )
        seen.add(identity)
        bind.execute(
            text("UPDATE inbound_work SET source_key=:key WHERE id=:id"),
            {"key": key, "id": row["id"]},
        )
    constraints = {item["name"] for item in inspect(bind).get_unique_constraints("inbound_work")}
    for name, columns in (
        ("uq_inbound_work_tenant_id", ["tenant_id", "id"]),
        ("uq_inbound_work_source", ["tenant_id", "user_id", "source_key"]),
    ):
        if name not in constraints:
            op.create_unique_constraint(name, "inbound_work", columns)
    if "fk_webhook_events_work_tenant" not in {
        item["name"] for item in inspect(bind).get_foreign_keys("webhook_events")
    }:
        op.create_foreign_key(
            "fk_webhook_events_work_tenant",
            "webhook_events",
            "inbound_work",
            ["tenant_id", "work_id"],
            ["tenant_id", "id"],
            ondelete="RESTRICT",
        )
    if "ix_webhook_events_work" not in {
        item["name"] for item in inspect(bind).get_indexes("webhook_events")
    }:
        op.create_index("ix_webhook_events_work", "webhook_events", ["tenant_id", "work_id"])
    bind.execute(
        text(
            "UPDATE webhook_events e SET work_id=w.id FROM inbound_work w "
            "WHERE e.tenant_id=w.tenant_id AND e.provider=w.provider AND e.webhook_id=w.webhook_id"
        )
    )


def downgrade():
    bind = op.get_bind()
    if bind.execute(text("SELECT 1 FROM webhook_events WHERE work_id IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Receipt mappings exist; rollback requires an approved recovery plan")
    if bind.execute(
        text("SELECT 1 FROM inbound_work WHERE source_key IS NOT NULL LIMIT 1")
    ).first():
        raise RuntimeError("Source identities exist; rollback requires an approved recovery plan")
    op.drop_index("ix_webhook_events_work", table_name="webhook_events")
    op.drop_constraint("fk_webhook_events_work_tenant", "webhook_events", type_="foreignkey")
    op.drop_column("webhook_events", "work_id")
    op.drop_constraint("uq_inbound_work_source", "inbound_work", type_="unique")
    op.drop_column("inbound_work", "source_key")
    op.drop_constraint("uq_inbound_work_tenant_id", "inbound_work", type_="unique")
