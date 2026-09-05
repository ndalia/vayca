"""Human approval records for policy-gated actions."""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import Field, field_validator

from .base import TenantScopedRecord
from .enums import ApprovalStatus


class Approval(TenantScopedRecord):
    trip_id: UUID
    proposed_action_id: UUID
    requested_by_user_id: UUID | None = None
    status: ApprovalStatus = ApprovalStatus.PENDING
    response: str | None = Field(default=None, max_length=10_000)
    responded_by_user_id: UUID | None = None
    requested_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    responded_at: datetime | None = None

    @field_validator("requested_at", "responded_at")
    @classmethod
    def normalize_optional_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include a timezone")
        return value.astimezone(UTC)
