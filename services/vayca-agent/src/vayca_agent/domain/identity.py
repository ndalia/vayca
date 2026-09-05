"""Identity and trip ownership records."""

from datetime import date
from uuid import UUID

from pydantic import Field, model_validator

from .base import TenantScopedRecord
from .enums import TripStatus


class User(TenantScopedRecord):
    display_name: str = Field(min_length=1, max_length=200)
    timezone: str = Field(default="UTC", min_length=1, max_length=100)
    home_airport: str | None = Field(default=None, min_length=3, max_length=3)


class Trip(TenantScopedRecord):
    owner_user_id: UUID
    member_user_ids: list[UUID] = Field(default_factory=list)
    name: str = Field(min_length=1, max_length=200)
    starts_on: date
    ends_on: date
    timezone: str = Field(default="UTC", min_length=1, max_length=100)
    status: TripStatus = TripStatus.PLANNED

    @model_validator(mode="after")
    def validate_dates(self) -> "Trip":
        if self.ends_on < self.starts_on:
            raise ValueError("ends_on must be on or after starts_on")
        return self
