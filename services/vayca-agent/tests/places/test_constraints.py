from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from vayca_agent.places.constraints import (
    BudgetLedger,
    BudgetPlan,
    CostEstimate,
    PriceObservation,
    Spend,
    Visit,
    aggregate_cost,
    build_day,
    can_visit,
    is_place_open,
    normalize_hours,
    replan,
    validate_itinerary,
)


def _hours(*, open_at: str = "09:00", close_at: str = "18:00") -> dict:
    return {
        "timezone": "UTC",
        "regular_hours": {
            "0": [{"open": open_at, "close": close_at}],
            "1": [{"open": open_at, "close": close_at}],
            "2": [{"open": open_at, "close": close_at}],
            "3": [{"open": open_at, "close": close_at}],
            "4": [{"open": open_at, "close": close_at}],
            "5": [{"open": open_at, "close": close_at}],
            "6": [{"open": open_at, "close": close_at}],
        },
    }


def _cost(amount: str, *, high: str | None = None) -> CostEstimate:
    expected = Decimal(amount)
    return CostEstimate(
        low_cost=expected,
        expected_cost=expected,
        high_cost=Decimal(high) if high is not None else expected,
        currency="USD",
        known=True,
    )


def _visit(
    place_id: str,
    arrival_at: datetime,
    *,
    duration: int = 60,
    cost: CostEstimate | None = None,
    hours: dict | None = None,
    travel_minutes: int = 0,
    fixed: bool = False,
) -> Visit:
    return Visit(
        place_id=place_id,
        arrival_at=arrival_at,
        duration_minutes=duration,
        cost=cost,
        hours=normalize_hours(hours or _hours()),
        travel_minutes=travel_minutes,
        fixed=fixed,
    )


def test_hours_normalize_timezone_special_dates_and_overnight() -> None:
    hours = normalize_hours(
        {
            "timezone": "America/Los_Angeles",
            "periods": [
                {
                    "open": {"day": 1, "hour": 9},
                    "close": {"day": 1, "hour": 17},
                },
                {
                    "open": {"day": 2, "hour": 22},
                    "close": {"day": 3, "hour": 2},
                },
            ],
            "special_hours": {
                "2026-09-07": [{"open": "10:00", "close": "12:00"}],
            },
        }
    )
    assert hours.timezone == "America/Los_Angeles"
    assert is_place_open(hours, datetime.fromisoformat("2026-09-07T10:30:00-07:00")) is True
    assert is_place_open(hours, datetime.fromisoformat("2026-09-07T13:00:00-07:00")) is False
    assert is_place_open(hours, datetime.fromisoformat("2026-09-09T01:00:00-07:00")) is True

    overnight = can_visit(
        "overnight",
        hours,
        datetime.fromisoformat("2026-09-08T23:00:00-07:00"),
        120,
    )
    too_late = can_visit(
        "overnight",
        hours,
        datetime.fromisoformat("2026-09-08T23:00:00-07:00"),
        181,
    )
    assert overnight.allowed is True
    assert too_late.status == "CLOSES_BEFORE_VISIT_FINISHES"


def test_hours_unknown_stale_low_confidence_and_permanent_closure_are_safe() -> None:
    at = datetime(2026, 9, 13, 10, tzinfo=UTC)
    unknown = normalize_hours(None)
    assert is_place_open(unknown, at) is None
    assert can_visit("unknown", unknown, at, 30).status == "UNKNOWN_HOURS"

    stale = normalize_hours(
        {
            **_hours(),
            "freshness_expires_at": "2026-09-12T00:00:00+00:00",
        }
    )
    assert can_visit("stale", stale, at, 30).status == "STALE_HOURS"

    low = normalize_hours({**_hours(), "confidence": 0.49})
    assert can_visit("low", low, at, 30).status == "LOW_CONFIDENCE_HOURS"

    closed = normalize_hours({"business_status": "CLOSED_PERMANENTLY"})
    assert is_place_open(closed, at) is False
    assert can_visit("closed", closed, at, 30).status == "PLACE_CLOSED"


def test_price_aggregation_preserves_zero_and_rejects_non_finite_decimal() -> None:
    observed_at = datetime(2026, 9, 1, tzinfo=UTC)
    observations = [
        PriceObservation(
            typical_amount=Decimal("0"),
            currency="usd",
            source="official",
            observed_at=observed_at,
            confidence=Decimal("1"),
        ),
        PriceObservation(
            typical_amount=Decimal("10"),
            currency="USD",
            source="user",
            observed_at=observed_at,
            confidence=Decimal("1"),
        ),
    ]
    estimate = aggregate_cost(observations, now=datetime(2026, 9, 2, tzinfo=UTC))
    assert estimate.known is True
    assert estimate.low_cost == Decimal("0")
    assert estimate.expected_cost == Decimal("5")
    assert estimate.high_cost == Decimal("10")

    with pytest.raises(ValidationError):
        PriceObservation(
            typical_amount="NaN",
            currency="USD",
            source="bad-source",
            observed_at=observed_at,
        )
    with pytest.raises(ValidationError):
        CostEstimate(expected_cost="Infinity", currency="USD", known=True)


def test_budget_ledger_refuses_unknown_or_mixed_currency_totals_and_zero_limits() -> None:
    ledger = BudgetLedger()
    ledger.add_planned("a", "activity", _cost("5"))
    ledger.add_planned("b", "activity", CostEstimate())
    assert ledger.expected_total(currency="USD") is None
    assert ledger.category_expected("activity", currency="USD") is None

    mixed = BudgetLedger(
        planned=[
            ("usd", "activity", _cost("5")),
            (
                "eur",
                "activity",
                CostEstimate(
                    expected_cost="5",
                    currency="EUR",
                    known=True,
                ),
            ),
        ]
    )
    assert mixed.expected_total() is None
    assert mixed.expected_total(currency="USD") is None
    mixed.add_spend(Spend(amount="1", currency="USD"))
    mixed.add_spend(Spend(amount="1", currency="EUR"))
    assert mixed.actual_total() is None
    assert mixed.actual_total(currency="USD") is None

    zero_budget = BudgetPlan(currency="USD", soft_limit="0", hard_limit="0")
    assert validate_itinerary(
        [_visit("free", datetime(2026, 9, 13, 10, tzinfo=UTC), cost=_cost("0"))],
        budget=zero_budget,
        trip_start=date(2026, 9, 13),
        trip_end=date(2026, 9, 13),
    ).valid
    over_zero = validate_itinerary(
        [_visit("paid", datetime(2026, 9, 13, 10, tzinfo=UTC), cost=_cost("1"))],
        budget=zero_budget,
        trip_start=date(2026, 9, 13),
        trip_end=date(2026, 9, 13),
    )
    assert over_zero.valid is False
    assert any(item.code == "OVER_BUDGET" for item in over_zero.violations)


def test_validate_itinerary_reports_hard_constraints_and_actual_overspend() -> None:
    start = datetime(2026, 9, 13, 10, tzinfo=UTC)
    first = _visit("first", start, cost=_cost("10"), duration=60)
    second = _visit(
        "second",
        start + timedelta(minutes=70),
        cost=_cost("20", high="30"),
        duration=60,
        travel_minutes=20,
    )
    invalid = validate_itinerary(
        [first, second],
        budget=BudgetPlan(currency="USD", hard_limit="50"),
        trip_start=date(2026, 9, 13),
        trip_end=date(2026, 9, 13),
        actual_spend=[Spend(amount="51", currency="USD")],
    )
    codes = {item.code for item in invalid.violations}
    assert invalid.valid is False
    assert "TRAVEL_TIME_CONFLICT" in codes
    assert "OVER_BUDGET" in codes
    assert invalid.expected_spend == Decimal("81")

    unknown_price = validate_itinerary(
        [_visit("unknown-price", start, cost=None)],
        trip_start=date(2026, 9, 13),
        trip_end=date(2026, 9, 13),
    )
    assert unknown_price.valid is False
    assert {item.code for item in unknown_price.violations} == {"UNKNOWN_PRICE"}


def test_build_day_greedily_skips_unknown_closed_and_over_budget_candidates() -> None:
    day = date(2026, 9, 13)
    start = datetime(2026, 9, 13, 9, tzinfo=UTC)
    end = datetime(2026, 9, 13, 17, tzinfo=UTC)
    closed_hours = {**_hours(), "special_hours": {day.isoformat(): []}}
    candidates = [
        {"id": "unknown", "hours": _hours(), "duration_minutes": 30},
        {
            "id": "closed",
            "hours": closed_hours,
            "cost": _cost("5"),
            "duration_minutes": 30,
        },
        {
            "id": "chosen",
            "hours": _hours(),
            "cost": _cost("5"),
            "duration_minutes": 60,
        },
        {
            "id": "too-expensive",
            "hours": _hours(),
            "cost": _cost("20"),
            "duration_minutes": 60,
        },
    ]
    result = build_day(
        candidates,
        day,
        start_at=start,
        end_at=end,
        budget=BudgetPlan(currency="USD", hard_limit="10"),
    )
    assert [item.place_id for item in result.visits] == ["chosen"]
    assert set(result.skipped_place_ids) == {"unknown", "closed", "too-expensive"}
    assert result.validation.valid is True


def test_replan_preserves_fixed_visits_avoids_duplicates_and_respects_tired_limit() -> None:
    now = datetime(2026, 9, 13, 12, tzinfo=UTC)
    fixed = _visit(
        "fixed",
        now + timedelta(minutes=20),
        duration=30,
        cost=_cost("10"),
        fixed=True,
    )
    old_flexible = _visit(
        "old-flexible",
        now + timedelta(hours=3),
        duration=45,
        cost=_cost("10"),
    )
    candidates = [
        {"id": "fixed", "hours": _hours(), "cost": _cost("1"), "duration_minutes": 30},
        {"id": "long", "hours": _hours(), "cost": _cost("5"), "duration_minutes": 90},
        {"id": "after-fixed", "hours": _hours(), "cost": _cost("30"), "duration_minutes": 45},
    ]
    result = replan(
        [fixed, old_flexible],
        candidates,
        now=now,
        day_end=datetime(2026, 9, 13, 18, tzinfo=UTC),
        budget=BudgetPlan(currency="USD", hard_limit="100"),
        unexpected_spend=Decimal("20"),
        tired=True,
        travel_minutes=lambda previous, candidate: 5 if previous.place_id == "fixed" else 0,
    )
    ids = [item.place_id for item in result.visits]
    assert ids.count("fixed") == 1
    assert "old-flexible" in result.removed_place_ids
    assert "fixed" not in ids[1:]
    assert "after-fixed" in ids
    assert all(item.duration_minutes <= 60 for item in result.visits if item.place_id != "fixed")
    after = next(item for item in result.visits if item.place_id == "after-fixed")
    fixed_end = fixed.arrival_at + timedelta(minutes=fixed.duration_minutes)
    assert after.arrival_at == fixed_end + timedelta(minutes=5)
    assert result.ledger.actual_total(currency="USD") == Decimal("20")
    assert result.validation.valid is True
