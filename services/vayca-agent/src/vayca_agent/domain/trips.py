"""Trip itinerary records and deterministic dependency edges."""

from datetime import datetime
from uuid import UUID

from pydantic import Field, model_validator

from .base import Metadata, TenantScopedRecord
from .enums import DependencyType, TripItemKind


class TripItem(TenantScopedRecord):
    trip_id: UUID
    kind: TripItemKind
    title: str = Field(min_length=1, max_length=300)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    timezone: str | None = Field(default=None, min_length=1, max_length=100)
    location: str | None = Field(default=None, max_length=500)
    provider: str | None = Field(default=None, max_length=100)
    external_id: str | None = Field(default=None, max_length=200)
    confirmation_code: str | None = Field(default=None, max_length=200)
    metadata: Metadata = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_window(self) -> "TripItem":
        if self.starts_at and self.starts_at.tzinfo is None:
            raise ValueError("starts_at must include a timezone")
        if self.ends_at and self.ends_at.tzinfo is None:
            raise ValueError("ends_at must include a timezone")
        if self.starts_at and self.ends_at and self.ends_at < self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class TripDependency(TenantScopedRecord):
    trip_id: UUID
    source_item_id: UUID
    target_item_id: UUID
    relationship: DependencyType
    buffer_minutes: int | None = Field(default=None, ge=0)
