"""Small, deterministic hours, cost, budget, and itinerary constraints.

This module deliberately accepts provider-shaped mappings at the boundary and
returns typed values after normalization. It has no database or provider
imports, so a planner can validate a proposal with already available facts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator

from vayca_agent.domain.base import DomainModel


def _zone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown IANA timezone: {value}") from exc
    return value


def _aware(value: datetime, *, name: str = "datetime") -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return value


def _finite_decimal(value: Any, *, name: str) -> Decimal | None:
    """Parse a monetary value without allowing NaN or infinity through."""

    if value is None:
        return None
    try:
        parsed = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite decimal") from exc
    if not parsed.is_finite():
        raise ValueError(f"{name} must be a finite decimal")
    return parsed


def _currency(value: str | None) -> str | None:
    return value.upper() if value is not None else None


def _first_limit(*limits: Decimal | None) -> Decimal | None:
    for limit in limits:
        if limit is not None:
            return limit
    return None


class OpeningInterval(DomainModel):
    """Minutes from midnight; ``close_minute`` may reach the following day."""

    open_minute: int = Field(ge=0, le=1_439)
    close_minute: int = Field(ge=1, le=2_880)

    @model_validator(mode="after")
    def valid_range(self) -> OpeningInterval:
        if self.close_minute <= self.open_minute:
            raise ValueError("opening interval must close after it opens")
        return self


class ClosureWindow(DomainModel):
    starts_at: datetime
    ends_at: datetime
    reason: str = Field(default="temporary closure", max_length=300)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def aware_timestamp(cls, value: datetime) -> datetime:
        return _aware(value)

    @model_validator(mode="after")
    def ordered(self) -> ClosureWindow:
        if self.ends_at <= self.starts_at:
            raise ValueError("closure must end after it starts")
        return self


class OpeningHours(DomainModel):
    """Normalized opening-hours evidence.

    Weekday keys use the Google convention (0 Sunday through 6 Saturday),
    which also avoids translating existing Places API periods at call sites.
    Date-specific maps override the regular weekly map for that date.
    """

    timezone: str = "UTC"
    regular_hours: dict[int, tuple[OpeningInterval, ...]] = Field(default_factory=dict)
    special_hours: dict[date, tuple[OpeningInterval, ...]] = Field(default_factory=dict)
    holiday_hours: dict[date, tuple[OpeningInterval, ...]] = Field(default_factory=dict)
    temporary_closures: tuple[ClosureWindow, ...] = ()
    permanent_closure: bool = False
    last_verified_at: datetime | None = None
    freshness_expires_at: datetime | None = None
    source: str | None = Field(default=None, max_length=120)
    confidence: float | None = Field(default=None, ge=0, le=1)

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        return _zone(value)

    @field_validator("last_verified_at", "freshness_expires_at")
    @classmethod
    def aware_metadata(cls, value: datetime | None) -> datetime | None:
        return _aware(value, name="hours timestamp") if value is not None else None

    @field_validator("regular_hours")
    @classmethod
    def valid_weekdays(
        cls, value: dict[int, tuple[OpeningInterval, ...]]
    ) -> dict[int, tuple[OpeningInterval, ...]]:
        if any(day < 0 or day > 6 for day in value):
            raise ValueError("regular hours weekday keys must be 0 through 6")
        return value

    @property
    def known(self) -> bool:
        return bool(self.regular_hours or self.special_hours or self.holiday_hours)

    def stale(self, at: datetime) -> bool:
        return self.freshness_expires_at is not None and at >= self.freshness_expires_at

    def low_confidence(self, threshold: float = 0.5) -> bool:
        return self.confidence is not None and self.confidence < threshold


class HoursCheck(DomainModel):
    allowed: bool
    status: str
    reason: str
    place_id: str | None = None
    closes_at: datetime | None = None


class VisitCheck(HoursCheck):
    arrival_at: datetime
    finishes_at: datetime
    safety_buffer_minutes: int = Field(ge=0)


class PriceObservation(DomainModel):
    """One source observation; contradictory observations remain separate."""

    amount_low: Decimal | None = Field(default=None, ge=0)
    amount_high: Decimal | None = Field(default=None, ge=0)
    typical_amount: Decimal | None = Field(default=None, ge=0)
    currency: str = Field(min_length=3, max_length=3)
    unit: str = Field(default="per_person", min_length=1, max_length=40)
    source: str = Field(min_length=1, max_length=120)
    observed_at: datetime
    freshness_expires_at: datetime | None = None
    confidence: Decimal = Field(default=Decimal("0.5"), ge=0, le=1)
    price_type: str = Field(default="experience", min_length=1, max_length=80)

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value: str) -> str:
        return value.upper()

    @field_validator("amount_low", "amount_high", "typical_amount", "confidence", mode="before")
    @classmethod
    def finite_decimal_fields(cls, value: Any) -> Decimal | None:
        return _finite_decimal(value, name="price value")

    @field_validator("observed_at", "freshness_expires_at")
    @classmethod
    def aware_timestamp(cls, value: datetime | None) -> datetime | None:
        return _aware(value, name="price timestamp") if value is not None else None

    @model_validator(mode="after")
    def valid_range(self) -> PriceObservation:
        if self.amount_low is None and self.amount_high is None and self.typical_amount is None:
            raise ValueError("a price observation needs at least one amount")
        if (
            self.amount_low is not None
            and self.amount_high is not None
            and self.amount_high < self.amount_low
        ):
            raise ValueError("price high cannot be below price low")
        if self.typical_amount is not None:
            if self.amount_low is not None and self.typical_amount < self.amount_low:
                raise ValueError("typical price cannot be below price low")
            if self.amount_high is not None and self.typical_amount > self.amount_high:
                raise ValueError("typical price cannot exceed price high")
        return self


class CostEstimate(DomainModel):
    """Resolved monetary estimate; unknown amounts remain ``None``."""

    low_cost: Decimal | None = Field(default=None, ge=0)
    expected_cost: Decimal | None = Field(default=None, ge=0)
    high_cost: Decimal | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    unit: str = Field(default="per_person", min_length=1, max_length=40)
    confidence: Decimal = Field(default=Decimal("0"), ge=0, le=1)
    source: str = Field(default="unknown", min_length=1, max_length=120)
    known: bool = False

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value: str | None) -> str | None:
        return _currency(value)

    @field_validator("low_cost", "expected_cost", "high_cost", "confidence", mode="before")
    @classmethod
    def finite_decimal_fields(cls, value: Any) -> Decimal | None:
        return _finite_decimal(value, name="cost value")

    @model_validator(mode="after")
    def valid_amounts(self) -> CostEstimate:
        if not self.known and any(
            item is not None for item in (self.low_cost, self.expected_cost, self.high_cost)
        ):
            raise ValueError("unknown cost cannot carry a monetary amount")
        if self.known and self.expected_cost is None:
            raise ValueError("known cost needs an expected amount")
        if self.known and self.currency is None:
            raise ValueError("known cost needs a currency")
        if (
            self.low_cost is not None
            and self.high_cost is not None
            and self.high_cost < self.low_cost
        ):
            raise ValueError("cost high cannot be below cost low")
        if self.expected_cost is not None:
            if self.low_cost is not None and self.expected_cost < self.low_cost:
                raise ValueError("expected cost cannot be below cost low")
            if self.high_cost is not None and self.expected_cost > self.high_cost:
                raise ValueError("expected cost cannot exceed cost high")
        return self


class BudgetPlan(DomainModel):
    currency: str = Field(min_length=3, max_length=3)
    soft_limit: Decimal | None = Field(default=None, ge=0)
    hard_limit: Decimal | None = Field(default=None, ge=0)
    daily_soft_limit: Decimal | None = Field(default=None, ge=0)
    daily_hard_limit: Decimal | None = Field(default=None, ge=0)
    category_limits: dict[str, Decimal] = Field(default_factory=dict)
    uncertainty_buffer: Decimal = Field(default=Decimal("0"), ge=0)

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value: str) -> str:
        return value.upper()

    @field_validator(
        "soft_limit",
        "hard_limit",
        "daily_soft_limit",
        "daily_hard_limit",
        "uncertainty_buffer",
        mode="before",
    )
    @classmethod
    def finite_decimal_fields(cls, value: Any) -> Decimal | None:
        return _finite_decimal(value, name="budget value")

    @field_validator("category_limits", mode="before")
    @classmethod
    def finite_category_limits(cls, value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value
        result = {
            str(category): _finite_decimal(amount, name="category budget")
            for category, amount in value.items()
        }
        if any(amount is not None and amount < 0 for amount in result.values()):
            raise ValueError("category budget limits cannot be negative")
        return result

    @model_validator(mode="after")
    def limits_ordered(self) -> BudgetPlan:
        if (
            self.soft_limit is not None
            and self.hard_limit is not None
            and self.hard_limit < self.soft_limit
        ):
            raise ValueError("hard budget cannot be below soft budget")
        if (
            self.daily_soft_limit is not None
            and self.daily_hard_limit is not None
            and self.daily_hard_limit < self.daily_soft_limit
        ):
            raise ValueError("daily hard budget cannot be below daily soft budget")
        return self


class Spend(DomainModel):
    amount: Decimal = Field(ge=0)
    currency: str = Field(min_length=3, max_length=3)
    category: str = Field(default="other", min_length=1, max_length=80)
    item_id: str | None = Field(default=None, max_length=200)
    occurred_at: datetime | None = None

    @field_validator("currency")
    @classmethod
    def currency_code(cls, value: str) -> str:
        return value.upper()

    @field_validator("amount", mode="before")
    @classmethod
    def finite_amount(cls, value: Any) -> Decimal | None:
        return _finite_decimal(value, name="spend amount")

    @field_validator("occurred_at")
    @classmethod
    def aware_timestamp(cls, value: datetime | None) -> datetime | None:
        return _aware(value, name="spend timestamp") if value is not None else None


class BudgetLedger(DomainModel):
    planned: list[tuple[str, str, CostEstimate]] = Field(default_factory=list)
    actual: list[Spend] = Field(default_factory=list)

    def add_planned(self, item_id: str, category: str, cost: CostEstimate) -> None:
        self.planned.append((item_id, category, cost))

    def add_spend(self, spend: Spend) -> None:
        self.actual.append(spend)

    @staticmethod
    def _target_currency(currency: str | None) -> str | None:
        return _currency(currency)

    def _planned_values(self, *, high: bool, currency: str | None = None) -> list[Decimal] | None:
        target = self._target_currency(currency)
        values: list[Decimal] = []
        currencies: set[str] = set()
        for _, _, cost in self.planned:
            if not cost.known or cost.currency is None:
                return None
            if target is not None and cost.currency != target:
                return None
            currencies.add(cost.currency)
            if high:
                value = cost.high_cost if cost.high_cost is not None else cost.expected_cost
            else:
                value = cost.expected_cost
            if value is None:
                return None
            values.append(value)
        if target is None and len(currencies) > 1:
            return None
        return values

    def _actual_values(self, *, currency: str | None = None) -> list[Decimal] | None:
        target = self._target_currency(currency)
        currencies = {spend.currency for spend in self.actual}
        if target is not None and any(value != target for value in currencies):
            return None
        if target is None and len(currencies) > 1:
            return None
        return [spend.amount for spend in self.actual]

    def expected_total(self, *, currency: str | None = None) -> Decimal | None:
        values = self._planned_values(high=False, currency=currency)
        if values is None:
            return None
        return sum(values, Decimal("0")) if values else Decimal("0")

    def high_total(self, *, currency: str | None = None) -> Decimal | None:
        values = self._planned_values(high=True, currency=currency)
        if values is None:
            return None
        return sum(values, Decimal("0")) if values else Decimal("0")

    def actual_total(self, *, currency: str | None = None) -> Decimal | None:
        values = self._actual_values(currency=currency)
        return None if values is None else sum(values, Decimal("0"))

    def category_expected(self, category: str, *, currency: str | None = None) -> Decimal | None:
        entries = [(kind, cost) for _, kind, cost in self.planned if kind == category]
        target = self._target_currency(currency)
        currencies: set[str] = set()
        values: list[Decimal] = []
        for _, cost in entries:
            if not cost.known or cost.expected_cost is None or cost.currency is None:
                return None
            if target is not None and cost.currency != target:
                return None
            currencies.add(cost.currency)
            values.append(cost.expected_cost)
        if target is None and len(currencies) > 1:
            return None
        return sum(values, Decimal("0"))

    def remaining_expected(self, budget: BudgetPlan) -> Decimal | None:
        total = self.expected_total(currency=budget.currency)
        actual = self.actual_total(currency=budget.currency)
        limit = _first_limit(
            budget.hard_limit,
            budget.daily_hard_limit,
            budget.soft_limit,
            budget.daily_soft_limit,
        )
        if total is None or actual is None or limit is None:
            return None
        return limit - total - actual

    def remaining_hard(self, budget: BudgetPlan) -> Decimal | None:
        total = self.high_total(currency=budget.currency)
        actual = self.actual_total(currency=budget.currency)
        if total is None or actual is None or budget.hard_limit is None:
            return None
        return budget.hard_limit - total - actual - budget.uncertainty_buffer


class Visit(DomainModel):
    place_id: str = Field(min_length=1, max_length=500)
    title: str = Field(default="", max_length=300)
    arrival_at: datetime
    duration_minutes: int = Field(ge=1, le=10_080)
    cost: CostEstimate | None = None
    hours: OpeningHours | None = None
    travel_minutes: int = Field(default=0, ge=0, le=10_080)
    reservation_at: datetime | None = None
    ticket_at: datetime | None = None
    category: str = Field(default="activity", min_length=1, max_length=80)
    fixed: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("arrival_at", "reservation_at", "ticket_at")
    @classmethod
    def aware_timestamp(cls, value: datetime | None) -> datetime | None:
        return _aware(value, name="visit timestamp") if value is not None else None


class ItineraryViolation(DomainModel):
    code: str = Field(min_length=1, max_length=80)
    place_id: str | None = None
    message: str = Field(min_length=1, max_length=500)
    hard: bool = True
    details: dict[str, Any] = Field(default_factory=dict)


class ItineraryValidation(DomainModel):
    valid: bool
    violations: list[ItineraryViolation] = Field(default_factory=list)
    expected_spend: Decimal | None = None
    conservative_spend: Decimal | None = None
    remaining_budget: Decimal | None = None


class ItineraryBuild(DomainModel):
    visits: list[Visit] = Field(default_factory=list)
    skipped_place_ids: list[str] = Field(default_factory=list)
    validation: ItineraryValidation
    ledger: BudgetLedger


class ReplanResult(DomainModel):
    visits: list[Visit]
    removed_place_ids: list[str] = Field(default_factory=list)
    ledger: BudgetLedger
    validation: ItineraryValidation


def _minute(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        parts = value.split(":")
        if len(parts) == 2 and all(part.isdigit() for part in parts):
            hour, minute = (int(part) for part in parts)
            if 0 <= hour < 24 and 0 <= minute < 60:
                return hour * 60 + minute
    raise ValueError("time must be HH:MM or integer minutes")


def _raw_point(value: Any) -> tuple[int, int]:
    if not isinstance(value, Mapping):
        raise ValueError("opening point must be an object")
    day = value.get("day")
    hour = value.get("hour", 0)
    minute = value.get("minute", 0)
    if (
        type(day) is not int
        or not 0 <= day <= 6
        or type(hour) is not int
        or not 0 <= hour < 24
        or type(minute) is not int
        or not 0 <= minute < 60
    ):
        raise ValueError("opening point has invalid day/hour/minute")
    return day, hour * 60 + minute


def _interval(value: Any) -> OpeningInterval:
    if isinstance(value, OpeningInterval):
        return value
    if not isinstance(value, Mapping):
        raise ValueError("opening interval must be an object")
    if "open_minute" in value or "close_minute" in value:
        opened = _minute(value["open_minute"])
        closed = _minute(value["close_minute"])
    else:
        opened = _minute(value.get("open", value.get("opens")))
        closed = _minute(value.get("close", value.get("closes")))
    if closed <= opened:
        closed += 1_440
    return OpeningInterval(open_minute=opened, close_minute=closed)


def _periods(periods: Any) -> dict[int, tuple[OpeningInterval, ...]]:
    if not isinstance(periods, (list, tuple)):
        raise ValueError("opening periods must be a list")
    grouped: dict[int, list[OpeningInterval]] = {}
    for period in periods:
        if not isinstance(period, Mapping) or "open" not in period:
            raise ValueError("opening period is incomplete")
        opened_day, opened_minute = _raw_point(period["open"])
        if "close" not in period:
            if opened_day == 0 and opened_minute == 0:
                interval = OpeningInterval(open_minute=0, close_minute=1_440)
            else:
                raise ValueError("opening period is missing close")
        else:
            closed_day, closed_minute = _raw_point(period["close"])
            if closed_day == opened_day and closed_minute == opened_minute:
                close = 1_440
            else:
                close = (closed_day - opened_day) * 1_440 + closed_minute
                if close <= 0:
                    close += 7 * 1_440
            interval = OpeningInterval(open_minute=opened_minute, close_minute=min(close, 2_880))
        grouped.setdefault(opened_day, []).append(interval)
    return {
        day: tuple(sorted(values, key=lambda item: item.open_minute))
        for day, values in grouped.items()
    }


def _date_periods(raw: Any) -> dict[date, tuple[OpeningInterval, ...]]:
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        result = {}
        for key, value in raw.items():
            try:
                day = date.fromisoformat(str(key))
                if isinstance(value, Mapping):
                    periods = value.get("periods", [])
                    by_weekday = _periods(periods)
                    result[day] = by_weekday.get((day.weekday() + 1) % 7, ())
                else:
                    result[day] = tuple(_interval(item) for item in value)
            except (TypeError, ValueError, KeyError):
                continue
        return result
    if isinstance(raw, (list, tuple)):
        result = {}
        for item in raw:
            if not isinstance(item, Mapping) or "date" not in item:
                continue
            try:
                day = date.fromisoformat(str(item["date"]))
                result[day] = _periods(item.get("periods", [])).get((day.weekday() + 1) % 7, ())
            except (TypeError, ValueError, KeyError):
                continue
        return result
    return {}


def _closures(raw: Any) -> tuple[ClosureWindow, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    result = []
    for item in raw:
        if isinstance(item, ClosureWindow):
            result.append(item)
            continue
        if not isinstance(item, Mapping):
            continue
        start, end = item.get("starts_at", item.get("start")), item.get("ends_at", item.get("end"))
        if not isinstance(start, datetime) or not isinstance(end, datetime):
            try:
                start, end = datetime.fromisoformat(str(start)), datetime.fromisoformat(str(end))
            except (TypeError, ValueError):
                continue
        try:
            result.append(
                ClosureWindow(
                    starts_at=_aware(start),
                    ends_at=_aware(end),
                    reason=str(item.get("reason", "temporary closure")),
                )
            )
        except ValueError:
            continue
    return tuple(result)


def normalize_hours(
    raw: OpeningHours | Mapping[str, Any] | None,
    *,
    timezone: str = "UTC",
    source: str | None = None,
    confidence: float | None = None,
) -> OpeningHours:
    """Normalize Google periods or the small internal mapping shape."""

    if isinstance(raw, OpeningHours):
        updates: dict[str, Any] = {}
        if source is not None:
            updates["source"] = source
        if confidence is not None:
            updates["confidence"] = confidence
        return raw.model_copy(update=updates) if updates else raw
    payload: dict[str, Any] = dict(raw or {}) if isinstance(raw, Mapping) else {}
    zone = str(payload.get("timezone") or timezone)
    regular_raw = payload.get(
        "regular_hours",
        payload.get("regular", payload.get("regular_opening_hours")),
    )
    if regular_raw is None and "periods" in payload:
        regular = _periods(payload["periods"])
    elif isinstance(regular_raw, Mapping):
        regular = {}
        for key, values in regular_raw.items():
            try:
                weekday = int(key)
                if isinstance(values, Mapping):
                    values = values.get("periods", [])
                regular[weekday] = tuple(_interval(value) for value in values)
            except (TypeError, ValueError, KeyError):
                continue
    else:
        regular = {}
    special = _date_periods(payload.get("special_hours", payload.get("special")))
    holiday = _date_periods(payload.get("holiday_hours", payload.get("holidays")))
    status = str(payload.get("business_status", payload.get("operating_status", ""))).upper()
    permanent = bool(payload.get("permanent_closure")) or status in {
        "CLOSED",
        "CLOSED_PERMANENTLY",
        "PERMANENTLY_CLOSED",
    }
    last_verified = payload.get("last_verified_at")
    freshness_expires = payload.get("freshness_expires_at")
    for key, value in (
        ("last_verified_at", last_verified),
        ("freshness_expires_at", freshness_expires),
    ):
        if isinstance(value, str):
            try:
                payload[key] = datetime.fromisoformat(value)
            except ValueError:
                payload.pop(key, None)
    return OpeningHours(
        timezone=zone,
        regular_hours=regular,
        special_hours=special,
        holiday_hours=holiday,
        temporary_closures=_closures(payload.get("temporary_closures", payload.get("closures"))),
        permanent_closure=permanent,
        last_verified_at=payload.get("last_verified_at"),
        freshness_expires_at=payload.get("freshness_expires_at"),
        source=source or payload.get("source"),
        confidence=confidence if confidence is not None else payload.get("confidence"),
    )


def _local(at: datetime, hours: OpeningHours) -> datetime:
    return _aware(at).astimezone(ZoneInfo(hours.timezone))


def _day_intervals(hours: OpeningHours, day: date) -> tuple[OpeningInterval, ...]:
    specific = (
        hours.holiday_hours.get(day) if day in hours.holiday_hours else hours.special_hours.get(day)
    )
    return (
        specific if specific is not None else hours.regular_hours.get((day.weekday() + 1) % 7, ())
    )


def _windows(hours: OpeningHours, day: date) -> list[tuple[int, int]]:
    current = _day_intervals(hours, day)
    previous_day = day - timedelta(days=1)
    previous = _day_intervals(hours, previous_day)
    windows = [
        (item.open_minute, min(item.close_minute, 1_440))
        for item in current
        if item.open_minute < 1_440
    ]
    windows.extend((0, item.close_minute - 1_440) for item in previous if item.close_minute > 1_440)
    return sorted((start, end) for start, end in windows if start < end)


def _hours_status(hours: OpeningHours, at: datetime) -> str | None:
    if hours.permanent_closure:
        return "PLACE_CLOSED"
    if hours.stale(at):
        return "STALE_HOURS"
    if hours.low_confidence():
        return "LOW_CONFIDENCE_HOURS"
    if not hours.known:
        return "UNKNOWN_HOURS"
    return None


def is_place_open(
    hours_or_raw: OpeningHours | Mapping[str, Any] | None, at: datetime
) -> bool | None:
    """Return ``None`` where hours are not safe enough to decide."""

    hours = normalize_hours(hours_or_raw)
    local = _local(at, hours)
    if _hours_status(hours, local) is not None:
        return False if hours.permanent_closure else None
    if any(window.starts_at <= at < window.ends_at for window in hours.temporary_closures):
        return False
    minute = local.hour * 60 + local.minute + local.second / 60
    return any(start <= minute < end for start, end in _windows(hours, local.date()))


def can_visit(
    place_id: str,
    hours_or_raw: OpeningHours | Mapping[str, Any] | None,
    arrival_at: datetime,
    expected_duration_minutes: int,
    safety_buffer_minutes: int = 0,
) -> VisitCheck:
    if expected_duration_minutes < 1 or safety_buffer_minutes < 0:
        raise ValueError("visit duration must be positive and safety buffer cannot be negative")
    hours = normalize_hours(hours_or_raw)
    arrival = _local(arrival_at, hours)
    finish = arrival_at + timedelta(minutes=expected_duration_minutes + safety_buffer_minutes)
    status = _hours_status(hours, arrival)
    if status:
        return VisitCheck(
            allowed=False,
            status=status,
            reason=status,
            place_id=place_id,
            arrival_at=arrival_at,
            finishes_at=finish,
            safety_buffer_minutes=safety_buffer_minutes,
        )
    if any(
        window.starts_at < finish and arrival_at < window.ends_at
        for window in hours.temporary_closures
    ):
        return VisitCheck(
            allowed=False,
            status="PLACE_CLOSED",
            reason="temporary closure overlaps visit",
            place_id=place_id,
            arrival_at=arrival_at,
            finishes_at=finish,
            safety_buffer_minutes=safety_buffer_minutes,
        )
    finish_local = finish.astimezone(ZoneInfo(hours.timezone))
    arrival_minute = arrival.hour * 60 + arrival.minute + arrival.second / 60
    finish_offset = (finish_local.date() - arrival.date()).days * 1_440
    finish_minute = (
        finish_local.hour * 60 + finish_local.minute + finish_local.second / 60 + finish_offset
    )
    # Keep overnight intervals as one span. Splitting an interval at midnight
    # would incorrectly reject a visit that starts before midnight and ends
    # after it.
    first_offset = -1
    last_offset = max(1, finish_offset // 1_440 + 1)
    timeline: list[tuple[int, int]] = []
    for day_offset in range(first_offset, last_offset + 1):
        opening_day = arrival.date() + timedelta(days=day_offset)
        timeline.extend(
            (
                day_offset * 1_440 + item.open_minute,
                day_offset * 1_440 + item.close_minute,
            )
            for item in _day_intervals(hours, opening_day)
        )
    for start, end in timeline:
        if start <= arrival_minute and finish_minute <= end:
            close_at = arrival.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
                minutes=end
            )
            return VisitCheck(
                allowed=True,
                status="OPEN",
                reason="visit fits opening hours",
                place_id=place_id,
                arrival_at=arrival_at,
                finishes_at=finish,
                safety_buffer_minutes=safety_buffer_minutes,
                closes_at=close_at.astimezone(arrival_at.tzinfo),
            )
    return VisitCheck(
        allowed=False,
        status="CLOSES_BEFORE_VISIT_FINISHES",
        reason="place closes before visit and safety buffer finish",
        place_id=place_id,
        arrival_at=arrival_at,
        finishes_at=finish,
        safety_buffer_minutes=safety_buffer_minutes,
    )


def aggregate_cost(
    observations: Sequence[PriceObservation | Mapping[str, Any]], *, now: datetime | None = None
) -> CostEstimate:
    """Aggregate same-currency observations, excluding expired evidence."""

    current = datetime.now(UTC) if now is None else _aware(now, name="now")
    normalized = [
        observation
        if isinstance(observation, PriceObservation)
        else PriceObservation.model_validate(observation)
        for observation in observations
    ]
    usable = [
        item
        for item in normalized
        if item.freshness_expires_at is None or current < item.freshness_expires_at
    ]
    if not usable:
        return CostEstimate()
    currencies = {item.currency for item in usable}
    units = {item.unit for item in usable}
    if len(currencies) != 1 or len(units) != 1:
        return CostEstimate()
    currency = next(iter(currencies))

    def value(item: PriceObservation, key: str) -> Decimal | None:
        values = {
            "amount_low": (item.amount_low, item.typical_amount, item.amount_high),
            "amount_high": (item.amount_high, item.typical_amount, item.amount_low),
        }.get(key, (item.typical_amount, item.amount_low, item.amount_high))
        return next((amount for amount in values if amount is not None), None)

    # Decimal("0") is valid evidence, so do not use truthiness when selecting it.
    typicals: list[Decimal] = []
    for item in usable:
        typical = next(
            (
                candidate
                for candidate in (item.typical_amount, item.amount_low, item.amount_high)
                if candidate is not None
            ),
            None,
        )
        if typical is None:
            return CostEstimate()
        typicals.append(typical)
    lows = [value(item, "amount_low") for item in usable]
    highs = [value(item, "amount_high") for item in usable]
    weighted = sum(
        (amount * item.confidence for amount, item in zip(typicals, usable, strict=True)),
        Decimal("0"),
    )
    weight = sum((item.confidence for item in usable), Decimal("0"))
    expected = weighted / weight if weight else None
    if expected is None:
        return CostEstimate()
    return CostEstimate(
        low_cost=min(item for item in lows if item is not None),
        expected_cost=expected,
        high_cost=max(item for item in highs if item is not None),
        currency=currency,
        unit=usable[0].unit,
        confidence=min(Decimal("1"), weight / Decimal(len(usable))),
        source="aggregate:" + ",".join(sorted({item.source for item in usable})),
        known=True,
    )


def _cost(value: Any) -> CostEstimate | None:
    if isinstance(value, CostEstimate):
        return value
    if isinstance(value, Mapping):
        try:
            return CostEstimate.model_validate(value)
        except (TypeError, ValueError):
            return None
    return None


def _spend(value: Spend | Mapping[str, Any]) -> Spend:
    if isinstance(value, Spend):
        return value
    return Spend.model_validate(value)


_VISIT_FIELDS = {
    "place_id",
    "title",
    "arrival_at",
    "duration_minutes",
    "cost",
    "hours",
    "travel_minutes",
    "reservation_at",
    "ticket_at",
    "category",
    "fixed",
    "metadata",
}


def _visit(value: Visit | Mapping[str, Any]) -> Visit:
    if isinstance(value, Visit):
        return value
    payload = dict(value)
    payload.setdefault("place_id", payload.get("id"))
    payload.setdefault("arrival_at", payload.get("starts_at"))
    payload.setdefault("duration_minutes", payload.get("visit_minutes", payload.get("duration")))
    payload.setdefault("travel_minutes", payload.get("travel_minutes") or 0)
    payload["cost"] = _cost(payload.get("cost") or payload.get("cost_estimate"))
    if payload.get("hours") is None and payload.get("opening_hours") is not None:
        payload["hours"] = normalize_hours(payload["opening_hours"])
    elif isinstance(payload.get("hours"), Mapping):
        payload["hours"] = normalize_hours(payload["hours"])
    return Visit.model_validate(
        {key: value for key, value in payload.items() if key in _VISIT_FIELDS}
    )


def validate_itinerary(
    visits: Sequence[Visit | Mapping[str, Any]],
    *,
    budget: BudgetPlan | None = None,
    trip_start: datetime | date | None = None,
    trip_end: datetime | date | None = None,
    safety_buffer_minutes: int = 0,
    now: datetime | None = None,
    actual_spend: Sequence[Spend | Mapping[str, Any]] = (),
) -> ItineraryValidation:
    """Validate hours, commitments, travel, dates, and monetary constraints.

    Unknown hours and prices produce hard violations. ``actual_spend`` is kept
    separate from planned visits so replanning can account for money already
    spent without rewriting the proposed itinerary.
    """

    if safety_buffer_minutes < 0:
        raise ValueError("safety buffer cannot be negative")
    if now is not None:
        _aware(now, name="now")
    if isinstance(trip_start, datetime):
        _aware(trip_start, name="trip_start")
    if isinstance(trip_end, datetime):
        _aware(trip_end, name="trip_end")
    normalized = [_visit(value) for value in visits]
    actual = [_spend(value) for value in actual_spend]
    violations: list[ItineraryViolation] = []
    ledger = BudgetLedger(actual=actual)
    budget_currency = budget.currency if budget is not None else None

    for visit in normalized:
        finish = visit.arrival_at + timedelta(minutes=visit.duration_minutes)
        if isinstance(trip_start, date) and not isinstance(trip_start, datetime):
            if visit.arrival_at.date() < trip_start:
                violations.append(
                    ItineraryViolation(
                        code="TRIP_DATE_CONFLICT",
                        place_id=visit.place_id,
                        message="visit starts before trip window",
                    )
                )
        elif isinstance(trip_start, datetime) and visit.arrival_at < trip_start:
            violations.append(
                ItineraryViolation(
                    code="TRIP_DATE_CONFLICT",
                    place_id=visit.place_id,
                    message="visit starts before trip window",
                )
            )
        if isinstance(trip_end, date) and not isinstance(trip_end, datetime):
            if finish.date() > trip_end:
                violations.append(
                    ItineraryViolation(
                        code="TRIP_DATE_CONFLICT",
                        place_id=visit.place_id,
                        message="visit finishes after trip window",
                    )
                )
        elif isinstance(trip_end, datetime) and finish > trip_end:
            violations.append(
                ItineraryViolation(
                    code="TRIP_DATE_CONFLICT",
                    place_id=visit.place_id,
                    message="visit finishes after trip window",
                )
            )

        if visit.hours is None:
            violations.append(
                ItineraryViolation(
                    code="UNKNOWN_HOURS",
                    place_id=visit.place_id,
                    message="opening hours are unavailable",
                )
            )
        else:
            check = (
                None
                if now is not None and visit.hours.stale(now)
                else can_visit(
                    visit.place_id,
                    visit.hours,
                    visit.arrival_at,
                    visit.duration_minutes,
                    safety_buffer_minutes,
                )
            )
            if check is None:
                violations.append(
                    ItineraryViolation(
                        code="STALE_HOURS",
                        place_id=visit.place_id,
                        message="opening-hours evidence is stale",
                    )
                )
                check_status = None
            else:
                check_status = check.status
            if check_status in {
                "STALE_HOURS",
                "LOW_CONFIDENCE_HOURS",
                "UNKNOWN_HOURS",
                "PLACE_CLOSED",
                "CLOSES_BEFORE_VISIT_FINISHES",
            }:
                messages = {
                    "STALE_HOURS": "opening-hours evidence is stale",
                    "LOW_CONFIDENCE_HOURS": "opening-hours evidence has low confidence",
                    "UNKNOWN_HOURS": "opening hours are unavailable",
                    "PLACE_CLOSED": check.reason if check is not None else "place is closed",
                    "CLOSES_BEFORE_VISIT_FINISHES": (
                        check.reason if check is not None else "visit does not fit opening hours"
                    ),
                }
                violations.append(
                    ItineraryViolation(
                        code=check_status,
                        place_id=visit.place_id,
                        message=messages[check_status],
                    )
                )

        cost = visit.cost or CostEstimate()
        ledger.add_planned(visit.place_id, visit.category, cost)
        if not cost.known or cost.expected_cost is None:
            violations.append(
                ItineraryViolation(
                    code="UNKNOWN_PRICE",
                    place_id=visit.place_id,
                    message="cost is unknown and cannot be treated as free",
                )
            )
        elif budget is not None and cost.currency != budget_currency:
            violations.append(
                ItineraryViolation(
                    code="UNKNOWN_PRICE",
                    place_id=visit.place_id,
                    message="cost currency does not match budget",
                    details={"cost_currency": cost.currency, "budget_currency": budget_currency},
                )
            )

        for name, commitment in (
            ("reservation", visit.reservation_at),
            ("ticket", visit.ticket_at),
        ):
            if commitment is not None and not (visit.arrival_at <= commitment <= finish):
                violations.append(
                    ItineraryViolation(
                        code=(
                            "RESERVATION_CONFLICT"
                            if name == "reservation"
                            else "TICKET_TIME_CONFLICT"
                        ),
                        place_id=visit.place_id,
                        message=f"{name} time does not fit the visit",
                        details={"commitment_at": commitment.isoformat()},
                    )
                )

    ordered = sorted(normalized, key=lambda item: item.arrival_at)
    for previous, following in zip(ordered, ordered[1:], strict=False):
        previous_end = previous.arrival_at + timedelta(minutes=previous.duration_minutes)
        required = previous_end + timedelta(minutes=following.travel_minutes)
        if required > following.arrival_at:
            violations.append(
                ItineraryViolation(
                    code="TRAVEL_TIME_CONFLICT",
                    place_id=following.place_id,
                    message="travel time from the previous visit does not fit",
                    details={"required_arrival_at": required.isoformat()},
                )
            )

    planned_expected = ledger.expected_total(currency=budget_currency)
    planned_conservative = ledger.high_total(currency=budget_currency)
    actual_total = ledger.actual_total(currency=budget_currency)
    if budget is None:
        expected = planned_expected
        conservative = planned_conservative
        remaining = None
    elif actual_total is None:
        expected = None
        conservative = None
        remaining = None
        violations.append(
            ItineraryViolation(
                code="OVER_BUDGET",
                message="actual spend contains a currency different from the budget",
                details={"budget_currency": budget.currency},
            )
        )
    else:
        expected = planned_expected + actual_total if planned_expected is not None else None
        conservative = (
            planned_conservative + actual_total if planned_conservative is not None else None
        )
        limit = _first_limit(budget.hard_limit, budget.daily_hard_limit)
        soft_limit = _first_limit(budget.soft_limit, budget.daily_soft_limit)
        remaining_limit = _first_limit(limit, soft_limit)
        remaining = (
            remaining_limit - expected
            if remaining_limit is not None and expected is not None
            else None
        )

        if limit is not None:
            if actual_total > limit:
                violations.append(
                    ItineraryViolation(
                        code="OVER_BUDGET",
                        message="actual spend exceeds the hard budget",
                        details={"limit": str(limit), "actual": str(actual_total)},
                    )
                )
            elif conservative is not None and conservative + budget.uncertainty_buffer > limit:
                violations.append(
                    ItineraryViolation(
                        code="OVER_BUDGET",
                        message="conservative itinerary spend exceeds the hard budget",
                        details={
                            "limit": str(limit),
                            "conservative": str(conservative),
                        },
                    )
                )
        if soft_limit is not None and expected is not None and expected > soft_limit:
            violations.append(
                ItineraryViolation(
                    code="OVER_BUDGET",
                    message="expected itinerary spend exceeds the soft budget",
                    hard=False,
                    details={"limit": str(soft_limit), "expected": str(expected)},
                )
            )

        for category, category_limit in budget.category_limits.items():
            category_expected = ledger.category_expected(category, currency=budget.currency)
            category_actual = sum(
                (
                    spend.amount
                    for spend in actual
                    if spend.category == category and spend.currency == budget.currency
                ),
                Decimal("0"),
            )
            if category_expected is None:
                continue
            category_high_values: list[Decimal] = []
            category_high_unknown = False
            for _, kind, cost in ledger.planned:
                if kind != category or not cost.known or cost.currency != budget.currency:
                    continue
                value = cost.high_cost if cost.high_cost is not None else cost.expected_cost
                if value is None:
                    category_high_unknown = True
                    break
                category_high_values.append(value)
            if category_high_unknown:
                continue
            category_high = sum(category_high_values, Decimal("0"))
            if category_high + category_actual > category_limit:
                violations.append(
                    ItineraryViolation(
                        code="OVER_BUDGET",
                        message=f"{category} spend exceeds its category budget",
                        details={
                            "category": category,
                            "limit": str(category_limit),
                            "conservative": str(category_high + category_actual),
                        },
                    )
                )

    return ItineraryValidation(
        valid=not any(item.hard for item in violations),
        violations=violations,
        expected_spend=expected,
        conservative_spend=conservative,
        remaining_budget=remaining,
    )


def _candidate_visit(candidate: Mapping[str, Any], arrival: datetime, travel: int) -> Visit:
    payload = dict(candidate)
    payload["place_id"] = str(
        payload.get("place_id") or payload.get("id") or payload.get("source_url")
    )
    payload["title"] = str(payload.get("title") or payload.get("name") or payload["place_id"])
    payload["arrival_at"] = arrival
    payload["duration_minutes"] = int(
        payload.get("duration_minutes")
        or payload.get("visit_minutes")
        or payload.get("metadata", {}).get("expected_duration_minutes")
        or 60
    )
    payload["travel_minutes"] = travel
    payload["category"] = str(payload.get("category") or payload.get("kind") or "activity")
    payload["hours"] = normalize_hours(
        payload.get("hours") or payload.get("opening_hours") or payload.get("regular_opening_hours")
    )
    payload["cost"] = _cost(payload.get("cost") or payload.get("cost_estimate"))
    return Visit.model_validate(
        {key: value for key, value in payload.items() if key in _VISIT_FIELDS}
    )


def build_day(
    candidates: Sequence[Mapping[str, Any]],
    day: date | str,
    *,
    start_at: datetime,
    end_at: datetime,
    budget: BudgetPlan | None = None,
    max_stops: int | None = None,
    max_travel_minutes: int | None = None,
    max_visit_minutes: int | None = None,
    safety_buffer_minutes: int = 0,
    travel_minutes: Callable[[Visit | Mapping[str, Any], Mapping[str, Any]], int] | None = None,
    previous_visit: Visit | None = None,
) -> ItineraryBuild:
    """Greedily schedule already ranked candidates in the supplied order."""

    _aware(start_at, name="start_at")
    _aware(end_at, name="end_at")
    if end_at <= start_at:
        raise ValueError("day end must be after day start")
    if isinstance(day, str):
        day = date.fromisoformat(day)
    if max_stops is not None and max_stops < 0:
        raise ValueError("max_stops cannot be negative")
    if max_travel_minutes is not None and max_travel_minutes < 0:
        raise ValueError("max_travel_minutes cannot be negative")
    if max_visit_minutes is not None and max_visit_minutes < 1:
        raise ValueError("max_visit_minutes must be positive")
    if safety_buffer_minutes < 0:
        raise ValueError("safety buffer cannot be negative")
    selected: list[Visit] = []
    skipped: list[str] = []
    ledger = BudgetLedger()
    cursor = start_at
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        place_id = str(
            candidate.get("place_id") or candidate.get("id") or candidate.get("source_url") or ""
        )
        if not place_id:
            continue
        if max_stops is not None and len(selected) >= max_stops:
            skipped.append(place_id)
            continue
        try:
            metadata = candidate.get("metadata")
            metadata_duration = (
                metadata.get("expected_duration_minutes") if isinstance(metadata, Mapping) else None
            )
            duration = int(
                candidate.get("duration_minutes")
                or candidate.get("visit_minutes")
                or metadata_duration
                or 60
            )
        except (KeyError, TypeError, ValueError):
            skipped.append(place_id)
            continue
        if duration < 1:
            skipped.append(place_id)
            continue
        if max_visit_minutes is not None and duration > max_visit_minutes:
            skipped.append(place_id)
            continue
        try:
            travel = int(candidate.get("travel_minutes") or 0)
            if travel_minutes is not None:
                anchor = selected[-1] if selected else previous_visit
                if anchor is not None:
                    travel = int(travel_minutes(anchor, candidate))
        except (TypeError, ValueError):
            skipped.append(place_id)
            continue
        if travel < 0:
            skipped.append(place_id)
            continue
        if max_travel_minutes is not None and travel > max_travel_minutes:
            skipped.append(place_id)
            continue
        arrival = cursor + timedelta(minutes=travel)
        if arrival.date() != day:
            skipped.append(place_id)
            continue
        try:
            visit = _candidate_visit(candidate, arrival, travel)
        except (TypeError, ValueError):
            skipped.append(place_id)
            continue
        check = can_visit(visit.place_id, visit.hours, arrival, duration, safety_buffer_minutes)
        if (
            not check.allowed
            or arrival + timedelta(minutes=duration + safety_buffer_minutes) > end_at
        ):
            skipped.append(place_id)
            continue

        prefix = validate_itinerary(
            [*selected, visit],
            budget=budget,
            trip_start=start_at,
            trip_end=end_at,
            safety_buffer_minutes=safety_buffer_minutes,
        )
        if not prefix.valid:
            skipped.append(place_id)
            continue
        selected.append(visit)
        ledger.add_planned(visit.place_id, visit.category, visit.cost or CostEstimate())
        cursor = arrival + timedelta(minutes=duration + safety_buffer_minutes)
    validation = validate_itinerary(
        selected,
        budget=budget,
        trip_start=start_at,
        trip_end=end_at,
        safety_buffer_minutes=safety_buffer_minutes,
    )
    return ItineraryBuild(
        visits=selected,
        skipped_place_ids=skipped,
        validation=validation,
        ledger=ledger,
    )


build_one_day_itinerary = build_day


def replan(
    visits: Sequence[Visit | Mapping[str, Any]],
    candidates: Sequence[Mapping[str, Any]],
    *,
    now: datetime,
    day_end: datetime,
    budget: BudgetPlan,
    unexpected_spend: Decimal | int | float = Decimal("0"),
    tired: bool = False,
    fixed_place_ids: Sequence[str] = (),
    max_travel_minutes: int | None = None,
    safety_buffer_minutes: int = 0,
    travel_minutes: Callable[[Visit | Mapping[str, Any], Mapping[str, Any]], int] | None = None,
) -> ReplanResult:
    """Rebuild the flexible remainder after a spend or energy-state change."""

    _aware(now, name="now")
    _aware(day_end, name="day_end")
    if day_end <= now:
        raise ValueError("day_end must be after now")
    if safety_buffer_minutes < 0:
        raise ValueError("safety buffer cannot be negative")
    spend = _finite_decimal(unexpected_spend, name="unexpected spend")
    if spend is None:
        spend = Decimal("0")
    if spend < 0:
        raise ValueError("unexpected spend cannot be negative")

    existing = [_visit(value) for value in visits]
    fixed_ids = {str(value) for value in fixed_place_ids}
    fixed = [
        item
        for item in existing
        if item.fixed or item.place_id in fixed_ids or item.arrival_at < now
    ]
    removed_existing = [
        item.place_id for item in existing if item not in fixed and item.arrival_at >= now
    ]
    prior_actual = (
        [
            Spend(
                amount=spend,
                currency=budget.currency,
                category="other",
                occurred_at=now,
            )
        ]
        if spend
        else []
    )

    # Candidate IDs already represented by fixed or completed visits cannot be
    # scheduled a second time during a repair.
    fixed_place_id_set = {item.place_id for item in fixed}
    candidate_items: list[Mapping[str, Any]] = []
    candidate_ids: list[str] = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        place_id = str(
            candidate.get("place_id") or candidate.get("id") or candidate.get("source_url") or ""
        )
        if not place_id or place_id in fixed_place_id_set or place_id in candidate_ids:
            continue
        candidate_items.append(candidate)
        candidate_ids.append(place_id)

    def category_high(ledger: BudgetLedger, category: str) -> Decimal | None:
        values: list[Decimal] = []
        for _, kind, cost in ledger.planned:
            if kind != category:
                continue
            if not cost.known or cost.currency != budget.currency:
                return None
            value = cost.high_cost if cost.high_cost is not None else cost.expected_cost
            if value is None:
                return None
            values.append(value)
        return sum(values, Decimal("0"))

    def category_actual(ledger: BudgetLedger, category: str) -> Decimal | None:
        if any(item.currency != budget.currency for item in ledger.actual):
            return None
        return sum(
            (item.amount for item in ledger.actual if item.category == category),
            Decimal("0"),
        )

    def residual_budget(new_visits: Sequence[Visit]) -> BudgetPlan:
        ledger = BudgetLedger(actual=list(prior_actual))
        for item in fixed:
            ledger.add_planned(item.place_id, item.category, item.cost or CostEstimate())
        for item in new_visits:
            ledger.add_planned(item.place_id, item.category, item.cost or CostEstimate())
        actual_total = ledger.actual_total(currency=budget.currency)
        if actual_total is None:
            actual_total = Decimal("0")
        conservative = ledger.high_total(currency=budget.currency)
        expected = ledger.expected_total(currency=budget.currency)
        data = budget.model_dump()

        def residual(limit: Decimal | None, consumed: Decimal | None) -> Decimal | None:
            if limit is None:
                return None
            if consumed is None:
                return Decimal("0")
            return max(Decimal("0"), limit - consumed)

        hard_consumed = None if conservative is None else conservative + actual_total
        expected_consumed = None if expected is None else expected + actual_total
        data["hard_limit"] = residual(budget.hard_limit, hard_consumed)
        data["daily_hard_limit"] = residual(budget.daily_hard_limit, hard_consumed)
        data["soft_limit"] = residual(budget.soft_limit, expected_consumed)
        data["daily_soft_limit"] = residual(budget.daily_soft_limit, expected_consumed)
        if data["hard_limit"] is not None and data["soft_limit"] is not None:
            data["soft_limit"] = min(data["soft_limit"], data["hard_limit"])
        if data["daily_hard_limit"] is not None and data["daily_soft_limit"] is not None:
            data["daily_soft_limit"] = min(data["daily_soft_limit"], data["daily_hard_limit"])
        category_residuals: dict[str, Decimal | None] = {}
        for category, limit in budget.category_limits.items():
            category_total = category_high(ledger, category)
            category_spend = category_actual(ledger, category)
            consumed = (
                category_total + category_spend
                if category_total is not None and category_spend is not None
                else None
            )
            category_residuals[category] = residual(limit, consumed)
        data["category_limits"] = category_residuals
        return BudgetPlan.model_validate(data)

    # A fixed visit blocks a segment. Completed/in-progress visits also block
    # the cursor until their actual finish, so a replan cannot overlap them.
    cursor = now
    for item in fixed:
        finish = item.arrival_at + timedelta(minutes=item.duration_minutes + safety_buffer_minutes)
        if item.arrival_at < now < finish:
            cursor = max(cursor, finish)
    anchor = max(
        (item for item in fixed if item.arrival_at <= now),
        key=lambda item: item.arrival_at,
        default=None,
    )

    selected_new: list[Visit] = []
    skipped_candidate_ids: list[str] = []
    remaining_candidates = list(candidate_items)
    fixed_after_now = sorted(
        (item for item in fixed if item.arrival_at >= now),
        key=lambda item: item.arrival_at,
    )

    def schedule_segment(
        segment_start: datetime,
        segment_end: datetime,
        previous: Visit | None,
    ) -> None:
        nonlocal remaining_candidates
        if segment_end <= segment_start or not remaining_candidates:
            return
        build = build_day(
            remaining_candidates,
            now.date(),
            start_at=segment_start,
            end_at=segment_end,
            budget=residual_budget(selected_new),
            max_visit_minutes=60 if tired else None,
            max_travel_minutes=max_travel_minutes,
            safety_buffer_minutes=safety_buffer_minutes,
            travel_minutes=travel_minutes,
            previous_visit=previous,
        )
        selected_ids = {item.place_id for item in build.visits}
        selected_new.extend(build.visits)
        skipped_candidate_ids.extend(build.skipped_place_ids)
        remaining_candidates = [
            candidate
            for candidate in remaining_candidates
            if str(
                candidate.get("place_id")
                or candidate.get("id")
                or candidate.get("source_url")
                or ""
            )
            not in selected_ids
        ]

    for fixed_item in fixed_after_now:
        fixed_travel = max(0, fixed_item.travel_minutes)
        schedule_segment(
            cursor,
            fixed_item.arrival_at - timedelta(minutes=fixed_travel),
            anchor,
        )
        cursor = max(
            cursor,
            fixed_item.arrival_at
            + timedelta(minutes=fixed_item.duration_minutes + safety_buffer_minutes),
        )
        anchor = fixed_item
    schedule_segment(cursor, day_end, anchor)

    result_visits = sorted([*fixed, *selected_new], key=lambda item: item.arrival_at)
    ledger = BudgetLedger(actual=prior_actual)
    for item in result_visits:
        ledger.add_planned(item.place_id, item.category, item.cost or CostEstimate())
    selected_ids = {item.place_id for item in selected_new}
    removed_candidates = [place_id for place_id in candidate_ids if place_id not in selected_ids]
    removed = list(
        dict.fromkeys(
            removed_existing
            + removed_candidates
            + [item for item in skipped_candidate_ids if item not in selected_ids]
        )
    )
    earliest_date = min([now.date(), *(item.arrival_at.date() for item in result_visits)])
    validation = validate_itinerary(
        result_visits,
        budget=budget,
        trip_start=earliest_date,
        trip_end=day_end,
        safety_buffer_minutes=safety_buffer_minutes,
        now=now,
        actual_spend=prior_actual,
    )
    return ReplanResult(
        visits=result_visits,
        removed_place_ids=list(dict.fromkeys(removed)),
        ledger=ledger,
        validation=validation,
    )


replan_itinerary = replan


__all__ = [
    "BudgetLedger",
    "BudgetPlan",
    "ClosureWindow",
    "CostEstimate",
    "HoursCheck",
    "ItineraryBuild",
    "ItineraryValidation",
    "ItineraryViolation",
    "OpeningHours",
    "OpeningInterval",
    "PriceObservation",
    "ReplanResult",
    "Spend",
    "Visit",
    "VisitCheck",
    "aggregate_cost",
    "build_day",
    "build_one_day_itinerary",
    "can_visit",
    "is_place_open",
    "normalize_hours",
    "replan",
    "replan_itinerary",
    "validate_itinerary",
]
