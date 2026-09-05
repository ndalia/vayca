"""External provider and internal event envelopes."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import Field, field_validator

from .base import DomainModel, Metadata, TenantScopedRecord
from .enums import EventProcessingStatus


class ExternalEvent(TenantScopedRecord):
    trip_id: UUID | None = None
    user_id: UUID | None = None
    event_type: str = Field(min_length=1, max_length=200)
    source_provider: str = Field(min_length=1, max_length=100)
    external_event_id: str = Field(min_length=1, max_length=300)
    payload: Metadata = Field(default_factory=dict)
    processing_status: EventProcessingStatus = EventProcessingStatus.RECEIVED
    graph_thread_id: str | None = Field(default=None, max_length=300)
    received_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    processed_at: datetime | None = None
    error: str | None = Field(default=None, max_length=10_000)

    @field_validator("received_at", "occurred_at", "processed_at")
    @classmethod
    def normalize_optional_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include a timezone")
        return value.astimezone(UTC)


class AgentEvent(DomainModel):
    event_id: UUID = Field(default_factory=uuid4)
    tenant_id: UUID
    event_type: str = Field(min_length=1, max_length=200)
    aggregate_type: str = Field(min_length=1, max_length=100)
    aggregate_id: UUID | None = None
    payload: Metadata = Field(default_factory=dict)
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value.astimezone(UTC)
