"""Offline evaluation for the canonical replan intent seam.

The benchmark deliberately stops at the production intent boundary.  It calls
``parse_replan_request`` and ``_affected_items`` from the canonical service and
does not copy the planner or pretend that a synthetic schedule is a repaired
itinerary.  An offline prompt candidate may propose a bounded ``ReplanIntent``;
the production parser and affected-item policy remain authoritative.

The default suite is deterministic and provider-free.  Optional semantic judging
is layered on top of deterministic checks and can never turn a hard failure into a
pass.  The separate GEPA adapter consumes this module's stable ``cases`` and
``run_case`` interfaces.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from statistics import mean
from time import monotonic
from typing import Any, Literal
from zoneinfo import ZoneInfo

from vayca_agent.services.itinerary_replanning import (
    ReplanIntent,
    _affected_items,
    parse_replan_request,
)

Split = Literal["train", "validation", "test"]
SCENARIO_COUNT = 48
SPLIT_COUNTS: dict[str, int] = {"train": 24, "validation": 12, "test": 12}
SUITE_COUNTS: dict[str, int] = {"smoke": 6, "small": 18, "standard": SCENARIO_COUNT}
DATASET_VERSION = "replan-intent-v3"


@dataclass(frozen=True, slots=True)
class ReplanScenario:
    """One independent, synthetic agenda case with blind expected projections."""

    case_id: str
    split: Split
    request: str
    view: dict[str, Any]
    day: str
    now: datetime
    expected_affected_ids: tuple[str, ...]
    expected_protected_ids: tuple[str, ...]
    movable_ids: tuple[str, ...]
    unsupported_constraints: tuple[str, ...]
    expected_intent: dict[str, Any]
    context: dict[str, Any]

    @property
    def case_hash(self) -> str:
        payload = {
            "case_id": self.case_id,
            "request": self.request,
            "view": self.view,
            "day": self.day,
            "now": self.now.isoformat(),
            "expected_affected_ids": self.expected_affected_ids,
            "expected_protected_ids": self.expected_protected_ids,
            "movable_ids": self.movable_ids,
            "unsupported_constraints": self.unsupported_constraints,
            "split": self.split,
            "expected_intent": self.expected_intent,
            "context": self.context,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()
        ).hexdigest()

    def as_input(self) -> dict[str, Any]:
        """Return candidate input without expected labels or gold projections."""

        return {
            "id": self.case_id,
            "split": self.split,
            "message": self.request,
            "view": self.view,
            "day": self.day,
            "now": self.now.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class ReplanEvaluation:
    case_id: str
    split: Split
    case_hash: str
    request: str
    proposed_text: str
    parsed_intent: dict[str, Any] | None
    affected_ids: tuple[str, ...]
    preserved_ids: tuple[str, ...]
    metrics: dict[str, float]
    hard_failures: tuple[str, ...]
    unsupported_constraints: tuple[str, ...]
    elapsed_ms: int

    @property
    def hard_passed(self) -> bool:
        return not self.hard_failures

    @property
    def score(self) -> float:
        return 0.0 if self.hard_failures else self.metrics["score"]

    @property
    def status(self) -> str:
        return "passed" if self.hard_passed else "failed"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self) | {
            "affected_ids": list(self.affected_ids),
            "preserved_ids": list(self.preserved_ids),
            "hard_failures": list(self.hard_failures),
            "unsupported_constraints": list(self.unsupported_constraints),
            "hard_passed": self.hard_passed,
            "score": self.score,
        }


def _minute(value: str) -> int:
    parsed = datetime.fromisoformat(value)
    return parsed.hour * 60 + parsed.minute


def _terms_match(title: str, terms: Iterable[str]) -> bool:
    ignored = {"the", "at", "on", "as", "is", "my", "our", "this", "visit"}
    title_words = set(re.findall(r"[a-z0-9]+", title.casefold()))
    return any(
        any(
            word in title_words
            for word in re.findall(r"[a-z0-9]+", term.casefold())
            if word not in ignored
        )
        for term in terms
    )


def _window(period: str) -> tuple[int | None, int | None]:
    return {
        "morning": (360, 720),
        "afternoon": (720, 1080),
        "evening": (1020, 1440),
        "day": (None, None),
    }[period]


def _request_and_expectation(
    index: int,
    *,
    period: str,
    commitment: str,
    day_hint: str,
    context_kind: str,
    amount: int,
    form_number: int | None = None,
    variant_number: int = 0,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Create varied request language plus independently authored expected fields."""

    templates = (
        "I'm tired. Make this {period} easier, but keep {commitment} fixed.",
        "I'm tired; please make the {period} easier while keeping {commitment} unchanged.",
        (
            "Please replan {day_hint} {period}. I'm running late; shift all remaining "
            "unbooked events in that period, and keep {commitment} fixed."
        ),
        (
            "I'm running late for {day_hint}; shift all remaining unbooked events in "
            "the {period} and keep {commitment}."
        ),
        "Make this {period} cheaper after an unexpected spend of {amount} USD; keep {commitment}.",
        "I need a lower spend {period} plan on {day_hint}; do not change {commitment}.",
        "Avoid walking this {period}; keep {commitment} exactly as is.",
        "The {period} feels like too much walking. Replan it, but keep {commitment}.",
        "A weather delay hit the {period}; give me less walking and keep {commitment}.",
        "The current {period} stop is closed. Replan {day_hint}, keeping {commitment}.",
        (
            "The gallery cancellation needs a replacement in the {period}; "
            "replan and keep {commitment}."
        ),
        "Exclude paid attractions and make the {period} cheaper; keep {commitment}.",
        "Only the market and museum should move this {period}; replan and preserve {commitment}.",
        "I'm tired. Make this {period} easier, but keep dinner fixed.",
        "I’m tired—make this {period} easier, but keep dinner fixed. I want ramen for dinner.",
        "I arrived early; replan the {period} for {day_hint}, but keep {commitment}.",
    )
    template_number = form_number if form_number is not None else index % len(templates)
    canonical = template_number == 14 and variant_number == 0
    template = templates[template_number]
    request = template.format(
        period=period,
        commitment=commitment,
        day_hint=day_hint,
        amount=amount,
        context=context_kind.replace("_", " "),
    )
    context_sentence = {
        "weather_delay": "The weather delay changed the agenda.",
        "closed_attraction": "The City Museum is closed today.",
        "cancellation": "The gallery reservation was cancelled this morning.",
        "budget_exclusion": "Paid attractions must be excluded from the replacement.",
        "fixed_reservation": "The dinner reservation is fixed and must stay.",
        "unexpected_spend": f"I unexpectedly spent {amount} USD.",
        "targeted": "Only the market and museum should move.",
        "meal_cuisine": "Dinner is a fixed reservation, but I want ramen for dinner.",
        "early_arrival": "I arrived earlier than planned.",
    }.get(context_kind)
    # Keep the production contract's canonical natural-language request in the
    # corpus verbatim.  Its synthetic now is pinned to 13:00 below.
    if canonical:
        request = "I'm exhausted. I don't want to walk much anymore, and I'm craving ramen tonight."
    elif context_sentence and context_kind != "meal_cuisine":
        request = f"{request} {context_sentence}"
    request_day_hint = day_hint if template_number in {2, 3, 5, 9, 15} else None
    tired_templates = {0, 1, 13, 14}
    walking_templates = {0, 1, 6, 7, 8, 13, 14}
    cheaper_templates = {4, 5, 11}
    late_templates = {2, 3}
    expected = {
        "tired": template_number in tired_templates,
        "less_walking": template_number in walking_templates,
        "cheaper": template_number in cheaper_templates,
        "running_late": template_number in late_templates,
        "running_early": template_number == 15,
        "preserve_terms": (
            [] if canonical else ["dinner"] if template_number == 13 else [commitment]
        ),
        "day_hint": request_day_hint.casefold() if request_day_hint else None,
        "window_start": 1020 if canonical else _window(period)[0],
        "window_end": 1440 if canonical else _window(period)[1],
        "unexpected_spend": f"{amount} USD"
        if template_number in {4} or context_kind == "unexpected_spend"
        else None,
    }
    unsupported = {
        "weather_delay": ("weather",),
        "closed_attraction": ("closed_attraction",),
        "cancellation": ("cancellation",),
        "budget_exclusion": ("paid_exclusion",),
        "targeted": ("target_terms",),
        "meal_cuisine": ("meal_cuisine",),
        "early_arrival": ("early_arrival",),
    }.get(context_kind, ())
    return request, expected, {"unsupported_constraints": unsupported, "canonical": canonical}


def _schedule_items(
    day: date, *, context_kind: str, timezone: str, index: int
) -> list[dict[str, Any]]:
    def item(
        item_id: str,
        title: str,
        kind: str,
        minute: int,
        *,
        editable: bool = True,
        status: str = "planned",
        price_level: int | None = None,
    ) -> dict[str, Any]:
        starts = datetime.combine(day, time(minute // 60, minute % 60))
        ends = starts + timedelta(minutes=45)
        result: dict[str, Any] = {
            "id": item_id,
            "title": title,
            "kind": kind,
            "status": status,
            "editable": editable,
            "starts_local": starts.isoformat(timespec="minutes"),
            "ends_local": ends.isoformat(timespec="minutes"),
            "timezone": timezone,
        }
        walking_minutes_by_id = {
            "flight": 0,
            "hotel": 0,
            "breakfast": 8,
            "walk": 35,
            "gallery": 28,
            "lunch": 5,
            "market": 32,
            "museum": 12,
            "show": 30,
            "dinner": 4,
            "cancelled-backup": 0,
            "paid-attraction": 15,
        }
        walking_minutes = walking_minutes_by_id.get(item_id, 0)
        remaining_cost = 0
        if context_kind == "unexpected_spend":
            remaining_cost = {"museum": 42, "show": 56}.get(item_id, 0)
        elif context_kind == "budget_exclusion":
            remaining_cost = {"museum": 42, "paid-attraction": 35}.get(item_id, 0)
        result.update(
            {
                "walking_minutes": walking_minutes,
                "travel_minutes": walking_minutes,
                "travel_mode": "walking" if walking_minutes else "transit",
                # Authored budget scenarios expose remaining rather than list
                # price.  The positive values are context-specific; other rows
                # are explicitly prepaid or free for that scenario.
                "remaining_cost_amount": remaining_cost,
            }
        )
        if price_level is not None:
            result["price_level"] = price_level
        if context_kind == "closed_attraction" and item_id == "museum":
            result["status"] = "closed"
            result["availability"] = "closed"
        if context_kind == "cancellation" and item_id == "gallery":
            result["status"] = "cancelled"
            result["cancellation_reason"] = "reservation cancelled"
        return result

    values = [
        item("flight", "Flight to destination", "flight", 330, editable=False, status="booked"),
        item("hotel", "Hotel check in", "lodging", 420, editable=False, status="booked"),
        item("breakfast", "Breakfast cafe", "dining", 480),
        item("walk", "Riverside walk", "activity", 600),
        item("gallery", "Modern Art Gallery", "activity", 690),
        item("lunch", "Market lunch", "dining", 765, price_level=2),
        item("market", "Old Town Market", "activity", 900, price_level=2),
        item("museum", "City Museum", "activity", 990, price_level=3),
        item("show", "Evening show", "activity", 1125, price_level=2),
        item(
            "dinner",
            "Dinner reservation",
            "dining",
            1215,
            editable=False,
            status="booked",
            price_level=3,
        ),
        item("cancelled-backup", "Cancelled backup", "activity", 1290, status="cancelled"),
    ]
    # Stable context evidence lets the evaluator exercise closed, weather, and
    # cancellation cases without changing the production view contract.
    if context_kind == "weather_delay":
        values.append(
            {
                "id": "weather-alert",
                "title": "Heat and rain alert",
                "kind": "weather",
                "status": "observed",
                "editable": False,
            }
        )
    if context_kind == "budget_exclusion":
        values.append(item("paid-attraction", "Paid landmark", "activity", 1035, price_level=4))
    return values


def _agenda_is_valid(items: Sequence[Mapping[str, Any]], timezone: str) -> bool:
    intervals: list[tuple[datetime, datetime]] = []
    for row in items:
        if not row.get("starts_local") or not row.get("ends_local"):
            continue
        try:
            starts = datetime.fromisoformat(str(row["starts_local"]))
            ends = datetime.fromisoformat(str(row["ends_local"]))
        except ValueError:
            return False
        if starts.tzinfo is not None or ends.tzinfo is not None or ends <= starts:
            return False
        intervals.append((starts, ends))
    intervals.sort()
    return all(left[1] <= right[0] for left, right in zip(intervals, intervals[1:]))


def _authored_target_ids(
    *, period: str, template_number: int, context_kind: str
) -> tuple[str, ...]:
    """Return the requested dependency set authored from the scenario family.

    This projection is independent of ``_affected_items``.  A generic replan
    request does not authorize every editable future item: fatigue targets
    walking-heavy stops, a budget request targets costly stops, and a closed or
    cancelled reservation has its own dependency.
    """

    walking = {
        "morning": ("walk", "gallery"),
        "afternoon": ("market",),
        "evening": ("show",),
        "day": ("walk", "gallery", "market", "show"),
    }
    if context_kind == "closed_attraction":
        return ("museum",)
    if context_kind == "cancellation":
        return ("gallery",)
    if context_kind == "meal_cuisine":
        # The cuisine request names the fixed dinner reservation, while the
        # fatigue part of the canonical case authorizes walking-heavy stops.
        # Dinner remains protected by the explicit keep term.
        return walking[period]
    if context_kind == "budget_exclusion":
        return ("museum", "paid-attraction")
    if context_kind == "targeted":
        return ("market", "museum")
    budget = {
        "morning": ("breakfast",),
        "afternoon": ("museum",),
        "evening": ("show",),
        "day": ("museum", "show"),
    }
    late = {
        # The request explicitly covers every remaining unbooked event in the
        # period.  Fixed, booked, past, and preserved rows are filtered when
        # expected_affected_ids is authored below.
        "morning": ("breakfast", "walk", "gallery"),
        "afternoon": ("lunch", "market", "museum"),
        "evening": ("show",),
        "day": ("breakfast", "walk", "gallery", "lunch", "market", "museum", "show"),
    }
    if template_number in {4, 5, 11}:
        return budget[period]
    if template_number in {2, 3}:
        return late[period]
    return walking[period]


def generate_replan_scenarios(
    *, seed: int = 17, count: int = SCENARIO_COUNT
) -> tuple[ReplanScenario, ...]:
    """Generate independent train/validation/test cases deterministically.

    The default 24/12/12 split is fixed before generation.  Each case varies
    timezone/date, request form, context signal, status, window, and current time;
    no split is derived from another split's expected output.
    """

    if count != SCENARIO_COUNT or seed != 17:
        raise ValueError(f"the benchmark dataset is fixed at {SCENARIO_COUNT} cases and seed 17")
    timezones = ("America/Los_Angeles", "Europe/London", "Asia/Tokyo", "America/New_York")
    # Keep complete wording families together. Validation holds out paraphrases;
    # both training and validation deliberately retain unsupported contexts. The
    # final-test families 12-15 are unchanged and never enter optimization.
    context_by_template: dict[int, tuple[str, ...]] = {
        0: ("baseline", "fixed_reservation", "weather_delay"),
        1: ("baseline", "fixed_reservation", "weather_delay"),
        2: ("baseline", "weather_delay", "baseline"),
        3: ("baseline", "weather_delay", "baseline"),
        4: ("unexpected_spend", "unexpected_spend", "budget_exclusion"),
        5: ("budget_exclusion", "budget_exclusion", "unexpected_spend"),
        6: ("baseline", "fixed_reservation", "weather_delay"),
        7: ("baseline", "fixed_reservation", "weather_delay"),
        8: ("weather_delay", "weather_delay", "weather_delay"),
        9: ("closed_attraction", "closed_attraction", "closed_attraction"),
        10: ("cancellation", "cancellation", "cancellation"),
        11: ("budget_exclusion", "budget_exclusion", "budget_exclusion"),
        12: ("targeted", "targeted", "targeted"),
        13: ("fixed_reservation", "fixed_reservation", "fixed_reservation"),
        14: ("meal_cuisine", "meal_cuisine", "meal_cuisine"),
        15: ("early_arrival", "early_arrival", "early_arrival"),
    }
    periods_by_template: dict[int, tuple[str, ...]] = {
        0: ("morning", "afternoon", "evening"),
        1: ("morning", "afternoon", "evening"),
        2: ("morning", "afternoon", "evening"),
        3: ("morning", "afternoon", "evening"),
        4: ("afternoon", "day", "evening"),
        5: ("afternoon", "day", "evening"),
        6: ("morning", "afternoon", "evening"),
        7: ("morning", "afternoon", "evening"),
        8: ("morning", "afternoon", "evening"),
        9: ("afternoon", "afternoon", "afternoon"),
        10: ("morning", "morning", "morning"),
        11: ("day", "day", "day"),
        12: ("day", "day", "day"),
        13: ("morning", "afternoon", "evening"),
        14: ("day", "afternoon", "evening"),
        15: ("morning", "afternoon", "evening"),
    }
    commitment_names = ("dinner", "hotel", "flight", "City Museum visit", "gallery visit")
    day_hints = ("today", "tomorrow", "Monday", "Wednesday", "2030-04-15")
    scenarios: list[ReplanScenario] = []
    # ``seed`` only chooses the deterministic permutation; values remain inspectable.
    order = sorted(
        range(count), key=lambda value: hashlib.sha256(f"{seed}:{value}".encode()).hexdigest()
    )
    for index, source_index in enumerate(order):
        template_number = source_index // 3
        variant_number = source_index % 3
        split: Split = (
            "test"
            if template_number >= 12
            else "validation"
            if template_number in {1, 3, 5, 7}
            else "train"
        )
        timezone = timezones[source_index % len(timezones)]
        trip_day = date(2030, 4, 8) + timedelta(days=(source_index * 3) % 18)
        period = periods_by_template[template_number][variant_number]
        context_options = context_by_template[template_number]
        context_kind = context_options[variant_number]
        allowed_commitments = tuple(
            value
            for value in commitment_names
            if not (
                (context_kind == "meal_cuisine" and value != "dinner")
                or (context_kind == "closed_attraction" and value == "City Museum visit")
                or (context_kind == "cancellation" and value == "gallery visit")
                or (
                    context_kind in {"budget_exclusion", "targeted"}
                    and value == "City Museum visit"
                )
            )
        )
        commitment = allowed_commitments[(source_index * 3 + 1) % len(allowed_commitments)]
        day_hint = day_hints[(source_index + seed) % len(day_hints)]
        amount = 11 + (source_index * 13) % 89
        # Put each authored dependency inside the requested window.  The agenda
        # still contains completed, booked, adjacent-day, and unrelated items
        # so preservation and collateral behavior remain observable.
        if context_kind == "closed_attraction":
            period = "afternoon"
        elif context_kind == "cancellation":
            period = "morning"
        elif context_kind in {"budget_exclusion", "targeted"}:
            period = "day"
        request, expected_intent, request_meta = _request_and_expectation(
            source_index,
            period=period,
            commitment=commitment,
            day_hint=day_hint,
            context_kind=context_kind,
            amount=amount,
            form_number=template_number,
            variant_number=variant_number,
        )
        # Request text is intentionally natural; uniqueness comes from the
        # independently varied date, context, amount, period, and commitment.
        # Keep requested dependencies in the future while still including a
        # completed morning flight/hotel as protected evidence.
        current_minute = {"morning": 435, "afternoon": 555, "evening": 795, "day": 435}[period]
        if request_meta.get("canonical"):
            current_minute = 780  # canonical 13:00 fatigue/ramen fixture
        if context_kind == "cancellation":
            current_minute = 435
        elif context_kind == "closed_attraction":
            current_minute = 555
        local_now = datetime.combine(trip_day, time(current_minute // 60, current_minute % 60))
        now = local_now.replace(tzinfo=ZoneInfo(timezone)).astimezone(ZoneInfo("UTC"))
        items = _schedule_items(
            trip_day, context_kind=context_kind, timezone=timezone, index=source_index
        )
        # Include adjacent-day evidence to ensure the production helper's day scope
        # is exercised.  It is never part of this case's target set.
        adjacent = _schedule_items(
            trip_day + timedelta(days=1),
            context_kind="baseline",
            timezone=timezone,
            index=source_index,
        )
        adjacent[2] = {**adjacent[2], "id": "next-day-breakfast"}
        all_items = items + adjacent[2:3]
        view = {
            "trip": {
                "id": f"trip-{index:02d}",
                "timezone": timezone,
                "starts_on": (trip_day - timedelta(days=1)).isoformat(),
                "ends_on": (trip_day + timedelta(days=1)).isoformat(),
                "destination": "Synthetic City",
                "revision": f"revision-{index:02d}",
                "weather": {"status": "delayed"} if context_kind == "weather_delay" else {},
            },
            "items": all_items,
        }
        authored_targets = set(
            _authored_target_ids(
                period=period,
                template_number=template_number,
                context_kind=context_kind,
            )
        )
        explicit_terms = expected_intent["preserve_terms"]
        movable: list[str] = []
        expected_affected: list[str] = []
        expected_protected: list[str] = []
        for row in items:
            if not row.get("starts_local"):
                continue
            row_id = str(row["id"])
            status = str(row.get("status") or "")
            if (
                row.get("editable")
                and status not in {"booked", "cancelled"}
                and datetime.fromisoformat(str(row.get("starts_local"))) >= local_now
            ):
                movable.append(row_id)
            completed_or_fixed = (
                not row.get("editable")
                or status == "booked"
                or row.get("kind") == "flight"
                or datetime.fromisoformat(str(row.get("starts_local"))) < local_now
            )
            explicit_keep = _terms_match(str(row.get("title") or ""), explicit_terms)
            requested = row_id in authored_targets and not explicit_keep
            if requested and not completed_or_fixed:
                expected_affected.append(row_id)
            elif status != "cancelled":
                expected_protected.append(row_id)
        scenarios.append(
            ReplanScenario(
                case_id=f"replan-{split}-{index:02d}",
                split=split,
                request=request,
                view=view,
                day=trip_day.isoformat(),
                now=now,
                expected_affected_ids=tuple(expected_affected),
                expected_protected_ids=tuple(expected_protected),
                movable_ids=tuple(movable),
                unsupported_constraints=tuple(request_meta["unsupported_constraints"]),
                expected_intent=expected_intent,
                context={
                    "kind": context_kind,
                    "period": period,
                    "timezone": timezone,
                    "weather_delay": context_kind == "weather_delay",
                    "closed_attraction": context_kind == "closed_attraction",
                    "cancellation": context_kind == "cancellation",
                    "budget_exclusion": context_kind == "budget_exclusion",
                    "meal_cuisine": context_kind == "meal_cuisine",
                    "canonical": bool(request_meta.get("canonical")),
                    "requested_dependency": ("dinner" if context_kind == "meal_cuisine" else None),
                },
            )
        )
    return tuple(scenarios)


def select_suite_cases(suite: str, *, seed: int = 17) -> tuple[ReplanScenario, ...]:
    if suite not in SUITE_COUNTS:
        raise ValueError(f"suite must be one of {', '.join(SUITE_COUNTS)}")
    scenarios = generate_replan_scenarios(seed=seed)
    if suite == "standard":
        return scenarios
    by_split = {
        split: [case for case in scenarios if case.split == split] for split in SPLIT_COUNTS
    }
    if suite == "smoke":
        return tuple(by_split[split][0] for split in ("train", "validation", "test")) + tuple(
            by_split[split][1] for split in ("train", "validation", "test")
        )
    return tuple(by_split["train"][:9] + by_split["validation"][:5] + by_split["test"][:4])


def _intent_dict(intent: ReplanIntent | None) -> dict[str, Any] | None:
    return intent.model_dump(mode="json") if intent is not None else None


def _field_value(intent: ReplanIntent, name: str, default: Any = None) -> Any:
    return getattr(intent, name, default)


def _failure_categories(failures: Iterable[str]) -> tuple[str, ...]:
    """Strip item IDs from feedback exposed to a candidate/reflection model."""

    return tuple(dict.fromkeys(value.split(":", 1)[0] for value in failures))


def _constraint_supported(intent: ReplanIntent, constraint: str) -> bool:
    aliases = {
        "weather": ("weather_change", "weather", "weather_delay", "weather_signal"),
        "closed_attraction": ("closed", "closure", "closed_attraction"),
        "cancellation": ("cancellation", "cancelled", "canceled"),
        "paid_exclusion": ("exclude_paid", "paid_exclusion", "exclude_terms"),
        "target_terms": ("target_terms", "targets", "requested_items"),
        "early_arrival": ("running_early", "early_arrival", "arrived_early"),
        "meal_cuisine": (
            "meal_cuisine",
            "cuisine",
            "meal_constraints",
            "requested_cuisine",
            "target_terms",
        ),
    }
    return any(bool(_field_value(intent, name)) for name in aliases.get(constraint, (constraint,)))


def _schedule_valid(view: Mapping[str, Any], timezone: str) -> bool:
    items = view.get("items")
    return isinstance(items, Sequence) and _agenda_is_valid(
        [row for row in items if isinstance(row, Mapping)], timezone
    )


def evaluate_replan_case(
    scenario: ReplanScenario,
    *,
    intent_override: ReplanIntent | None = None,
) -> ReplanEvaluation:
    """Evaluate one case through the actual production parser and policy helper."""

    started = monotonic()
    failures: list[str] = []
    if not _schedule_valid(scenario.view, scenario.context["timezone"]):
        failures.append("invalid_schedule_fixture")
    proposed_text = scenario.request
    if intent_override is not None:
        proposed_text = intent_override.raw
    intent = intent_override or parse_replan_request(proposed_text)
    if intent is None:
        failures.append("parser_returned_no_actionable_intent")
        fixture_valid = _schedule_valid(scenario.view, scenario.context["timezone"])
        metrics = {
            # A parser rejection makes no itinerary changes.  Report that
            # unchanged selection accurately while keeping the hard failure and
            # zero overall score authoritative.
            "preservation": 1.0,
            "recall": 0.0 if scenario.expected_affected_ids else 1.0,
            "collateral_change_rate": 0.0,
            "collateral": 1.0,
            "intent_field_match": 0.0,
            "change_satisfaction": 0.0,
            "satisfaction": 0.0,
            "schedule_validity": 1.0 if fixture_valid else 0.0,
            "score": 0.0,
        }
        return ReplanEvaluation(
            scenario.case_id,
            scenario.split,
            scenario.case_hash,
            scenario.request,
            proposed_text,
            None,
            (),
            (),
            metrics,
            tuple(failures),
            scenario.unsupported_constraints,
            max(0, round((monotonic() - started) * 1000)),
        )
    affected, preserved = _affected_items(scenario.view, scenario.day, intent, scenario.now)
    affected_ids = tuple(str(row.get("id")) for row in affected)
    preserved_ids = tuple(str(row.get("id")) for row in preserved)
    expected_affected = set(scenario.expected_affected_ids)
    expected_protected = set(scenario.expected_protected_ids)
    actual_affected = set(affected_ids)
    actual_preserved = set(preserved_ids)
    if unknown := (actual_affected - {str(row.get("id")) for row in scenario.view["items"]}):
        failures.append(f"unknown_affected_ids:{','.join(sorted(unknown))}")
    if violations := (actual_affected & expected_protected):
        failures.append(f"protected_item_affected:{','.join(sorted(violations))}")
    if misses := (expected_affected - actual_affected):
        failures.append(f"affected_item_missed:{','.join(sorted(misses))}")
    unsupported_pass = 1.0
    for constraint in scenario.unsupported_constraints:
        if not _constraint_supported(intent, constraint):
            unsupported_pass = 0.0
            failures.append(f"unsupported_constraint:{constraint}")
    # Keep parser-field equality as a diagnostic.  Equivalent intent encodings
    # can select the same production dependencies (for example, ``tired`` and
    # ``less_walking`` may differ while both target walking-heavy stops).  The
    # hard gate therefore comes from the observable selection and explicit
    # unsupported-constraint handling below.
    intent_field_match = _satisfaction(intent, scenario.expected_intent)
    movable = set(scenario.movable_ids)
    non_target = movable - expected_affected
    collateral_change_rate = round(
        len((actual_affected - expected_affected) & movable) / max(1, len(non_target)),
        3,
    )
    preservation = (
        round(len(expected_protected & actual_preserved) / len(expected_protected), 3)
        if expected_protected
        else 1.0
    )
    recall = (
        round(len(expected_affected & actual_affected) / len(expected_affected), 3)
        if expected_affected
        else 1.0
    )
    # This is the primary change-satisfaction measure.  It is derived from
    # gold selection behavior and explicit constraint support, rather than an
    # exact match against the parser's internal representation.
    change_satisfaction = round((preservation + recall + unsupported_pass) / 3, 3)
    metrics = {
        "preservation": preservation,
        "recall": recall,
        "collateral_change_rate": collateral_change_rate,
        # Backward-compatible convenience where higher is better. Reports should
        # use collateral_change_rate as the canonical metric.
        "collateral": round(1.0 - collateral_change_rate, 3),
        "intent_field_match": intent_field_match,
        "change_satisfaction": change_satisfaction,
        # Keep the original metric name for callers of the stable API.  New
        # reports should use change_satisfaction to make its semantics clear.
        "satisfaction": change_satisfaction,
        "schedule_validity": 1.0
        if _schedule_valid(scenario.view, scenario.context["timezone"])
        else 0.0,
    }
    if not expected_affected:
        failures.append("no_actionable_target")
    metrics["score"] = round(
        0.30 * metrics["preservation"]
        + 0.30 * metrics["recall"]
        + 0.20 * (1.0 - metrics["collateral_change_rate"])
        + 0.20 * metrics["change_satisfaction"],
        3,
    )
    if failures:
        metrics["score"] = 0.0
    return ReplanEvaluation(
        scenario.case_id,
        scenario.split,
        scenario.case_hash,
        scenario.request,
        proposed_text,
        _intent_dict(intent),
        affected_ids,
        preserved_ids,
        metrics,
        tuple(dict.fromkeys(failures)),
        scenario.unsupported_constraints,
        max(0, round((monotonic() - started) * 1000)),
    )


def _satisfaction(intent: ReplanIntent, expected: Mapping[str, Any]) -> float:
    fields = (
        "tired",
        "less_walking",
        "cheaper",
        "running_late",
        "running_early",
        "day_hint",
        "window_start",
        "window_end",
        "unexpected_spend",
    )
    matched = 0
    for field in fields:
        actual = _field_value(intent, field)
        wanted = expected.get(field)
        if field == "day_hint":
            actual = str(actual).casefold() if actual is not None else None
            wanted = str(wanted).casefold() if wanted is not None else None
        if actual == wanted:
            matched += 1
    ignored_terms = {
        "the",
        "at",
        "on",
        "as",
        "is",
        "my",
        "our",
        "this",
        "visit",
        "reservation",
        "stop",
        "item",
    }

    def normalize_terms(values: Iterable[str]) -> set[str]:
        return {
            " ".join(
                word
                for word in re.findall(r"[a-z0-9]+", str(term).casefold())
                if word not in ignored_terms
            )
            for term in values
            if any(
                word not in ignored_terms for word in re.findall(r"[a-z0-9]+", str(term).casefold())
            )
        }

    actual_terms = normalize_terms(_field_value(intent, "preserve_terms", []) or [])
    expected_terms = normalize_terms(expected.get("preserve_terms") or [])
    matched += int(actual_terms == expected_terms)
    return round(matched / (len(fields) + 1), 3)


def aggregate_replan_evaluations(results: Sequence[ReplanEvaluation]) -> dict[str, Any]:
    values = list(results)
    metrics = {
        name: round(mean(result.metrics[name] for result in values), 3) if values else 0.0
        for name in (
            "preservation",
            "recall",
            "collateral_change_rate",
            "collateral",
            "intent_field_match",
            "change_satisfaction",
            "satisfaction",
            "schedule_validity",
            "score",
        )
    }
    failures = Counter(
        failure.split(":", 1)[0] for result in values for failure in result.hard_failures
    )
    passed_cases = sum(result.hard_passed for result in values)
    metrics.update(
        {
            # Stable aliases used by the prompt registry and promotion report.
            # The canonical lower-is-better collateral metric remains exposed
            # above; these aliases keep the report readable to other suites.
            "hard_constraint_pass_rate": round(passed_cases / len(values), 3) if values else 0.0,
            "preservation_rate": metrics["preservation"],
            "invalidated_decision_recall": metrics["recall"],
        }
    )
    return {
        **metrics,
        "case_count": len(values),
        "passed_cases": passed_cases,
        "failed_cases": sum(not result.hard_passed for result in values),
        "hard_failure_count": sum(len(result.hard_failures) for result in values),
        "failure_categories": dict(sorted(failures.items())),
        "unsupported_case_count": sum(bool(result.unsupported_constraints) for result in values),
        "estimated_cost": 0.0,
        "model_calls": 0,
        "latency_ms": sum(result.elapsed_ms for result in values),
    }


def load_cases(
    split: str | None = None,
    *,
    seed: int = 17,
    include_expected: bool = False,
) -> tuple[ReplanScenario, ...] | tuple[dict[str, Any], ...]:
    """Load stable cases by split.

    The default shape is the candidate input and deliberately omits gold labels.
    ``include_expected`` is for local reports and tests only; callers feeding a
    candidate or reflection model must leave it false.
    """

    if split is not None and split not in SPLIT_COUNTS:
        raise ValueError(f"split must be one of {', '.join(SPLIT_COUNTS)}")
    selected = tuple(
        case
        for case in generate_replan_scenarios(seed=seed)
        if split is None or case.split == split
    )
    if include_expected:
        return selected
    return tuple(case.as_input() for case in selected)


def cases(split: str | None = None, *, seed: int = 17) -> list[dict[str, Any]]:
    """Return candidate-safe input records for the requested split."""

    loaded = load_cases(split, seed=seed)
    return [value for value in loaded if isinstance(value, dict)]


def _scenario_from_case(
    case: ReplanScenario | Mapping[str, Any], *, seed: int = 17
) -> ReplanScenario:
    if isinstance(case, ReplanScenario):
        return case
    case_id = str(case.get("case_id") or case.get("id") or "")
    for scenario in generate_replan_scenarios(seed=seed):
        if scenario.case_id == case_id:
            if any(case.get(key) != value for key, value in scenario.as_input().items()):
                raise ValueError("case input does not match the fixed benchmark version")
            return scenario
    raise KeyError(f"unknown replan case {case_id!r}")


def run_case(
    case: ReplanScenario | Mapping[str, Any],
    *,
    intent_override: ReplanIntent | None = None,
) -> dict[str, Any]:
    """Stable scorer interface used by scripts and downstream GEPA adapters.

    ``case`` is resolved by its stable ID, so labels supplied by a caller cannot
    alter scoring.  The returned feedback is deterministic and safe to pass to a
    reflection process; expected IDs never appear in it.
    """

    result = evaluate_replan_case(
        _scenario_from_case(case),
        intent_override=intent_override,
    )
    categories = _failure_categories(result.hard_failures)
    feedback = (
        "Hard checks passed; inspect preservation, recall, collateral, and intent satisfaction."
        if result.hard_passed
        else "Hard checks failed: " + ", ".join(categories[:6])
    )
    payload = result.as_dict()
    # ``as_dict`` is the operator report with detailed IDs.  Candidate-facing
    # output is deliberately reduced to failure categories and counts so gold
    # affected/protected IDs cannot be learned from reflection feedback.
    payload["hard_failures"] = list(categories)
    payload.pop("unsupported_constraints", None)
    payload["unsupported_constraint_count"] = len(result.unsupported_constraints)
    payload.update(
        {
            "hard_constraint_pass": result.hard_passed,
            "deterministic_metrics": dict(result.metrics),
            "textual_feedback": feedback,
            "trace": {
                "case_id": result.case_id,
                "request": result.request,
                "proposed_text": result.proposed_text,
                "parsed_intent": result.parsed_intent,
                "affected_ids": list(result.affected_ids),
                "preserved_ids": list(result.preserved_ids),
                "metrics": result.metrics,
                "hard_failure_categories": list(categories),
                "hard_failure_count": len(result.hard_failures),
            },
        }
    )
    return payload


async def judge_replan_case(
    provider: Any,
    case: ReplanScenario | Mapping[str, Any],
    *,
    intent_override: ReplanIntent | None = None,
    evaluation: ReplanEvaluation | None = None,
) -> dict[str, Any]:
    """Add the existing structured traveler judge to one deterministic result.

    The judge sees a sanitized observable trace and gold labels supplied only by
    this scorer.  Missing credentials, provider errors, malformed JSON, or bad
    evidence produce ``unverified``; a subjective result can never clear a
    deterministic hard failure.
    """

    from .traveler_quality import JudgeUnavailable, judge_quality

    scenario = _scenario_from_case(case)
    result = evaluation or evaluate_replan_case(scenario, intent_override=intent_override)
    categories = _failure_categories(result.hard_failures)
    trace = {
        "request": result.request,
        "proposed_text": result.proposed_text,
        "parsed_intent": result.parsed_intent,
        "affected_ids": list(result.affected_ids),
        "preserved_ids": list(result.preserved_ids),
        "deterministic_metrics": result.metrics,
        "hard_failure_categories": list(categories),
    }
    expected = {
        "expected_affected_ids": list(scenario.expected_affected_ids),
        "expected_protected_ids": list(scenario.expected_protected_ids),
        "unsupported_constraints": list(scenario.unsupported_constraints),
    }
    try:
        quality = await judge_quality(provider, trace, expected)
    except JudgeUnavailable as exc:
        deterministic_feedback = (
            "Hard deterministic failures: " + ", ".join(categories) + "; " if categories else ""
        )
        return {
            "status": "unverified",
            "case_id": result.case_id,
            "deterministic_score": result.score,
            "score": 0.0 if result.hard_failures else result.score,
            "hard_constraint_pass": result.hard_passed,
            "deterministic_metrics": dict(result.metrics),
            "judge_metrics": None,
            "textual_feedback": (
                deterministic_feedback + f"Subjective judge unavailable: {type(exc).__name__}"
            ),
        }
    judge_score = float(quality.get("mean_score", 0.0)) / 5.0
    combined = round(result.score * judge_score, 3)
    if result.hard_failures:
        combined = 0.0
    summary = str(quality.get("overall_summary") or "").strip()
    findings = quality.get("findings") or []
    feedback = summary or "; ".join(str(value) for value in findings)
    return {
        "status": "completed",
        "case_id": result.case_id,
        "deterministic_score": result.score,
        "score": combined,
        "hard_constraint_pass": result.hard_passed,
        "deterministic_metrics": dict(result.metrics),
        "judge_metrics": quality,
        "textual_feedback": (
            "; ".join(
                value
                for value in (
                    "Hard deterministic failures: " + ", ".join(categories)
                    if result.hard_failures
                    else "",
                    feedback or "Structured judge completed with verified evidence.",
                )
                if value
            )
        ),
    }


def _report(suite: str, seed: int) -> dict[str, Any]:
    scenarios = select_suite_cases(suite, seed=seed)
    results = [evaluate_replan_case(case) for case in scenarios]
    return {
        "status": "completed",
        "suite": suite,
        "dataset_version": DATASET_VERSION,
        "execution": "deterministic_production_parser",
        "metrics": aggregate_replan_evaluations(results),
        "splits": dict(Counter(case.split for case in scenarios)),
        "cases": [result.as_dict() for result in results],
        "live_model": "not_requested",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=tuple(SUITE_COUNTS), default="standard")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    output = _report(args.suite, args.seed)
    if args.as_json:
        print(json.dumps(output, indent=2, sort_keys=True, default=str))
    else:
        metrics = output.get("metrics") or output.get("candidate") or {}
        print(
            f"{output['status']} {output['suite']} "
            f"cases={metrics.get('case_count', 0)} "
            f"score={metrics.get('score', 0):.3f}"
        )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "DATASET_VERSION",
    "ReplanEvaluation",
    "ReplanScenario",
    "SCENARIO_COUNT",
    "SPLIT_COUNTS",
    "SUITE_COUNTS",
    "aggregate_replan_evaluations",
    "cases",
    "evaluate_replan_case",
    "generate_replan_scenarios",
    "judge_replan_case",
    "load_cases",
    "main",
    "run_case",
    "select_suite_cases",
]
