"""Public day-planning inputs; ownership always comes from the authenticated grant."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AwareDatetime, Field, model_validator

from vayca_agent.domain.base import DomainModel

from .constraints import BudgetPlan


class DayRequest(DomainModel):
    day: date
    start_at: AwareDatetime
    end_at: AwareDatetime
    timezone: str = Field(min_length=1, max_length=80)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    travel_mode: Literal["walking", "driving", "transit"] = "walking"
    radius_m: float = Field(default=3000, gt=0, le=50_000, allow_inf_nan=False)
    categories: list[str] = Field(default_factory=list, max_length=20)
    budget: BudgetPlan
    max_stops: int = Field(default=6, ge=1, le=12)
    max_travel_minutes: int = Field(default=20, ge=0, le=120)
    safety_buffer_minutes: int = Field(default=5, ge=0, le=60)
    dietary_requirements: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def day_window(self) -> Self:
        try:
            zone = ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("timezone must be an IANA timezone") from exc
        object.__setattr__(self, "start_at", self.start_at.astimezone(zone))
        object.__setattr__(self, "end_at", self.end_at.astimezone(zone))
        if (
            self.start_at >= self.end_at
            or self.start_at.date() != self.day
            or self.end_at.date() != self.day
        ):
            raise ValueError("start and end must be ordered within the requested day")
        if self.end_at - self.start_at > timedelta(days=1):
            raise ValueError("day window cannot exceed 24 hours")
        return self


class ReplanRequest(DomainModel):
    plan_id: UUID
    now: AwareDatetime
    unexpected_spend: Decimal = Field(default=Decimal("0"), ge=0, allow_inf_nan=False)
    tired: bool = False
    idempotency_key: str = Field(min_length=1, max_length=100)
