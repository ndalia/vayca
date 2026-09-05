"""Proposed actions and idempotent execution records."""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import Field, field_validator

from .base import Metadata, TenantScopedRecord
from .enums import ActionType, ExecutionStatus


class ProposedAction(TenantScopedRecord):
    trip_id: UUID
    action_type: ActionType
    target_item_id: UUID | None = None
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(min_length=1, max_length=10_000)
    rationale: str = Field(default="", max_length=10_000)
    parameters: Metadata = Field(default_factory=dict)
    requires_approval: bool = False
    idempotency_key: str = Field(min_length=1, max_length=300)


class ExecutionRecord(TenantScopedRecord):
    proposed_action_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=300)
    status: ExecutionStatus = ExecutionStatus.PENDING
    started_at: datetime | None = None
    completed_at: datetime | None = None
    external_reference: str | None = Field(default=None, max_length=500)
    result: Metadata = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=10_000)

    @field_validator("started_at", "completed_at")
    @classmethod
    def normalize_optional_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include a timezone")
        return value.astimezone(UTC)


class AuditLog(TenantScopedRecord):
    actor_user_id: UUID | None = None
    event_type: str = Field(min_length=1, max_length=200)
    entity_type: str = Field(min_length=1, max_length=100)
    entity_id: UUID | None = None
    details: Metadata = Field(default_factory=dict)
