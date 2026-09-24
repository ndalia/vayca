"""Deterministic, revision-bound replans for the canonical itinerary."""

from __future__ import annotations

import re
from collections.abc import Mapping
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from vayca_agent.db.models import Conversation, TripItem
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.domain.providers import WeatherForecast
from vayca_agent.domain.replan import (
    ReplanDecisionMetadata,
    ReplanItemDecision,
    ReplanPreference,
    ReplanStateChanges,
    ReplanWeatherEvidence,
)
from vayca_agent.recommendation.geography import in_destination_or_day_trip
from vayca_agent.recommendation.models import SightseeingPreferences

from .execution_trace import record_trace, traced_execution
from .itinerary_drafts import get_or_freeze_draft
from .plans import (
    PlanConflict,
    PlanInput,
    _is_fixed,
    _revision,
    _same_instant,
    _snapshot_row,
    agenda,
    authorized_trip,
    save_plan,
    validate_operation_binding,
)
from .sightseeing import build_day_draft, fit_meal, trip_days


class ReplanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=3, max_length=500)
    day: date | None = None
    selected_option_id: UUID | None = None
    target_item_id: UUID | None = None
    request_id: UUID = Field(default_factory=uuid4)
    trip_id: UUID | None = None
    actor_user_id: UUID | None = None
    access_id: UUID | None = None
    access_mode: Literal["owner", "edit", "view"] | None = None


class ReplanAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: UUID
    option_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    expected_revision: datetime
    request_id: UUID
    trip_id: UUID | None = None
    actor_user_id: UUID | None = None
    access_id: UUID | None = None
    access_mode: Literal["owner", "edit", "view"] | None = None


class ReplanIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    raw: str
    tired: bool = False
    less_walking: bool = False
    cheaper: bool = False
    running_late: bool = False
    running_early: bool = False
    preserve_terms: list[str] = Field(default_factory=list, max_length=6)
    day_hint: str | None = None
    window_start: int | None = Field(default=None, ge=0, le=1440)
    window_end: int | None = Field(default=None, ge=0, le=1440)
    unexpected_spend: str | None = None
    target_terms: list[str] = Field(default_factory=list, max_length=4)
    requested_minute: int | None = Field(default=None, ge=0, le=1439)
    weather_change: str | None = Field(default=None, max_length=40)


def _clean_term(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip(" .,!?;:"))


def _positive_match(text: str, pattern: str) -> bool:
    for match in re.finditer(pattern, text):
        prefix = text[max(0, match.start() - 100) : match.start()]
        clause = re.split(r"[.,;!?]|\b(?:but|however|and)\b", prefix)[-1]
        if re.search(r"\b(?:not|never|don't|do not|no need)\b(?:\W+\w+){0,4}\W*$", clause):
            continue
        return True
    return False


def _weather_change(text: str) -> str | None:
    """Normalize an actionable weather change, leaving lookup-only messages alone."""

    lowered = text.casefold().replace("’", "'")
    if re.search(
        r"\b(?:don't|do not|doesn't|does not|never)\s+want\s+(?:the\s+)?"
        r"(?:weather|rain)\s+to\s+(?:change|affect|alter)\b",
        lowered,
    ):
        return None
    # Remove only negated weather clauses so an affirmative condition in a
    # later clause (for example, "no rain, but a storm is coming") survives.
    weather_clause = re.sub(
        r"\b(?:isn't|is not|aren't|are not|wasn't|was not|no|without)\s+"
        r"(?:the\s+)?(?:rain|raining|rainy|storm|stormy|snow|snowing|snowy|"
        r"wind|windy|heat|hot)\b",
        " ",
        lowered,
    )
    weather_clause = re.sub(
        r"\bthere\s+(?:is|are)\s+no\s+(?:rain|storm|snow|wind|heat)\b",
        " ",
        weather_clause,
    )
    condition = _normalize_weather_condition(weather_clause)
    if condition == "unknown":
        return None
    if not re.search(
        r"\b(?:replan|re-plan|move|replace|inside|indoors?|outdoors?|outdoor|avoid|"
        r"change|changed|delay|shift|keep|easier|less walking|walk|tired|fatigue|"
        r"fatigued|exhausted)\b",
        lowered,
    ):
        return None
    return condition


def _looks_like_replan_request(text: str) -> bool:
    """Recognize only actionable state changes, not generic recommendation asks."""

    lowered = text.casefold().replace("’", "'")
    weather_change = _weather_change(lowered)
    meal_change = bool(
        re.search(r"\b(?:tonight|dinner|lunch|breakfast|at\s+\d{1,2}(?:h)?)\b", lowered)
        and _target_terms(lowered, None)
    )
    return (
        bool(weather_change)
        or meal_change
        or bool(
            re.search(
                r"\b(?:replan|re-plan|less walking|avoid walking|no walking|without walking|"
                r"(?:don't|do not)\s+(?:want\s+to\s+)?walk|"
                r"(?:cannot|can't)\s+walk|walk\s+much|"
                r"walk\s+(?:less|much)|"
                r"make .{0,25}easier|i(?:'m| am) (?:tired|fatigued|exhausted)|"
                r"fatigue|fatigued|exhausted|"
                r"running late|running early|cheaper|lower spend|"
                r"unexpected spend|keep\s+(?:the\s+)?(?:dinner|lunch|breakfast|hotel|flight)|"
                r"keep .{0,50}(?:fixed|unchanged|as is|exactly\s+as\s+it\s+is))\b",
                lowered,
            )
        )
    )


def is_replan_request(text: str) -> bool:
    # Keep classification aligned with parsed negations while preserving the
    # existing clarification path for an explicit, underspecified replan.
    lowered = text.casefold().replace("’", "'")
    return parse_replan_request(text) is not None or _positive_match(lowered, r"\bre-?plan\b")


def parse_replan_request(text: str) -> ReplanIntent | None:
    """Parse bounded request-scoped constraints without changing saved preferences."""

    if not _looks_like_replan_request(text):
        return None
    lowered = text.casefold().replace("’", "'")
    weather_change = _weather_change(lowered)
    preserve_terms = []
    for match in re.finditer(
        r"\bkeep(?:ing)?\s+(?:the\s+)?(?P<term>dinner|lunch|breakfast|hotel|flight|[^,.!?;]{1,40})",
        lowered,
    ):
        term = _clean_term(match.group("term"))
        term = re.sub(r"\s+(?:fixed|unchanged|(?:exactly\s+)?as\s+(?:it\s+)?is)$", "", term)
        if term and term not in preserve_terms:
            preserve_terms.append(term)
    hint = None
    action_day = re.search(
        r"\b(?:re-?plan|change|repair)\s+(?:for\s+)?"
        r"(today|tomorrow|\d{4}-\d{2}-\d{2}|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        lowered,
    )
    iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", lowered)
    if action_day:
        hint = action_day.group(1)
    elif iso:
        hint = iso.group(1)
    else:
        for value in ("today", "tomorrow"):
            if re.search(rf"\b{value}\b", lowered):
                hint = value
                break
        if hint is None:
            weekday = re.search(
                r"\b(?:on\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
                lowered,
            )
            hint = weekday.group(1) if weekday else None
    window_start, window_end = None, None
    if re.search(r"\b(?:this\s+)?morning\b", lowered):
        window_start, window_end = 360, 720
    elif re.search(r"\b(?:this\s+)?afternoon\b", lowered):
        window_start, window_end = 720, 1080
    elif re.search(r"\b(?:this\s+)?(?:evening|tonight)\b", lowered):
        window_start, window_end = 1020, 1440
    spend = re.search(
        r"(?:spent|spend|unexpected(?:ly)?\s+spent|unexpected\s+spend)\s*"
        r"(?:[$€£]\s*)?(\d+(?:\.\d{1,2})?)\s*(USD|EUR|GBP)?|"
        r"([$€£])\s*(\d+(?:\.\d{1,2})?)",
        lowered,
    )
    unexpected_spend = None
    if spend:
        amount = spend.group(1) or spend.group(4)
        currency = spend.group(2) or {"$": "USD", "€": "EUR", "£": "GBP"}.get(spend.group(3), "")
        unexpected_spend = f"{amount} {currency}".strip()
    requested_minute = _requested_minute(lowered)
    target_terms = _target_terms(lowered, requested_minute)
    negative_target = bool(
        re.search(r"\b(?:don't|do not|never)\s+(?:want|need|like)\s+[a-z]", lowered)
    )
    tired = _positive_match(lowered, r"\b(?:tired|exhausted|fatigue|fatigued|hot)\b")
    less_walking = bool(
        re.search(
            r"\b(?:less walking|avoid walking|no walking|without walking|easier|"
            r"(?:don't|do not)\s+(?:want\s+to\s+)?walk|"
            r"(?:cannot|can't)\s+walk|walk\s+(?:less|much))\b",
            lowered,
        )
    )
    cheaper = _positive_match(lowered, r"\b(?:cheaper|lower spend|budget)\b")
    running_late = _positive_match(lowered, r"\brunning\s+late\b")
    running_early = _positive_match(lowered, r"\brunning\s+early\b")
    if negative_target and not any(
        (
            tired,
            less_walking,
            cheaper,
            running_late,
            running_early,
            weather_change,
            preserve_terms,
            unexpected_spend,
        )
    ):
        return None
    has_replan_action = bool(
        re.search(r"\b(?:replan|re-plan|repair|change|adjust|rearrange|redo)\b", lowered)
    )
    if window_start is not None and not any(
        (
            tired,
            less_walking,
            cheaper,
            running_late,
            running_early,
            weather_change,
            preserve_terms,
            unexpected_spend,
            target_terms,
            requested_minute is not None,
            has_replan_action,
        )
    ):
        return None
    if not any(
        (
            tired,
            less_walking,
            cheaper,
            running_late,
            running_early,
            weather_change,
            preserve_terms,
            window_start is not None,
            unexpected_spend,
            target_terms,
            requested_minute is not None,
        )
    ):
        return None
    return ReplanIntent(
        raw=text,
        tired=tired,
        less_walking=less_walking,
        cheaper=cheaper,
        running_late=running_late,
        running_early=running_early,
        preserve_terms=preserve_terms,
        day_hint=hint,
        window_start=window_start,
        window_end=window_end,
        unexpected_spend=unexpected_spend,
        target_terms=target_terms,
        requested_minute=requested_minute,
        weather_change=weather_change,
    )


def _requested_minute(text: str) -> int | None:
    """Parse an explicit local clock without claiming a timezone or provider fact."""

    match = re.search(
        r"\bat\s+(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<meridiem>[ap]m|h)?\b",
        text,
    )
    if not match:
        return None
    hour = int(match.group("hour"))
    minute = int(match.group("minute") or 0)
    meridiem = match.group("meridiem")
    if minute > 59:
        return None
    if meridiem == "h":
        if hour > 23:
            return None
    elif meridiem:
        if hour < 1 or hour > 12:
            return None
        hour = hour % 12 + (12 if meridiem == "pm" else 0)
    elif hour > 23:
        return None
    return hour * 60 + minute


def _target_terms(text: str, requested_minute: int | None) -> list[str]:
    """Extract a short food/place target while leaving broad recommendation text alone."""

    candidates: list[str] = []
    if requested_minute is not None:
        before_clock = re.search(
            r"\b(?P<term>[a-z][a-z0-9 &'/-]{1,50}?)\s+at\s+\d{1,2}(?::\d{2})?\s*(?:[ap]m|h)?\b",
            text,
        )
        if before_clock:
            if re.search(
                r"\b(?:don't|do not|never)\s+(?:want|need|like)\s+[^,.!?;]{0,60}\bat\b",
                text,
            ):
                before_clock = None
        if before_clock:
            candidate = before_clock.group("term")
            lowered_candidate = candidate.casefold()
            for marker in (
                "in the mood for ",
                "switch to ",
                "craving ",
                "crave ",
                "wanting ",
                "want ",
                "prefer ",
                "eat ",
            ):
                marker_at = lowered_candidate.rfind(marker)
                if marker_at >= 0:
                    candidate = candidate[marker_at + len(marker) :]
                    break
            candidates.append(candidate)
    for match in re.finditer(
        r"\b(?:(?:craving|crave)\s+|(?:in\s+the\s+mood\s+for|switch\s+to)\s+|"
        r"want(?:ing)?\s+(?!to\s+(?:walk|change|replan)|less\s+walking))(?P<term>"
        r"[a-z][a-z0-9 &'/-]{1,40}?)(?=\s+(?:at|around|for|tonight|today|"
        r"this\s+evening|tomorrow)\b|[,.!?]|$)",
        text,
    ):
        if re.search(r"\b(?:don't|do not|never)\s*$", text[: match.start()]):
            continue
        candidates.append(match.group("term"))
    cleaned: list[str] = []
    stop_words = {
        "a",
        "an",
        "at",
        "for",
        "lunch",
        "dinner",
        "eat",
        "meal",
        "please",
        "restaurant",
        "some",
        "switch",
        "the",
        "to",
        "want",
    }
    non_target_words = {
        "afternoon",
        "anything",
        "change",
        "day",
        "easier",
        "evening",
        "morning",
        "plan",
        "quiet",
        "quieter",
        "route",
        "schedule",
        "trip",
        "travel",
        "planning",
        "book",
        "booking",
        "reserve",
        "reservation",
        "see",
        "visit",
        "something",
        "walking",
        "walk",
    }
    for candidate in candidates:
        candidate = _clean_term(candidate)
        words = candidate.split()
        while words and words[0] in stop_words:
            words.pop(0)
        while words and words[-1] in stop_words:
            words.pop()
        value = " ".join(words)
        if re.search(r"\b(?:walk|walking|hike|hiking|trek|trekking)\b", value):
            continue
        if any(word in non_target_words for word in words):
            continue
        if value and value not in cleaned and value not in {"this", "that", "it"}:
            cleaned.append(value)
    return cleaned[:4]


def _local_day(item: Mapping[str, Any], timezone: str) -> str | None:
    if item.get("starts_local"):
        return str(item["starts_local"])[:10]
    if item.get("starts_at"):
        return (
            datetime.fromisoformat(str(item["starts_at"]))
            .astimezone(ZoneInfo(timezone))
            .date()
            .isoformat()
        )
    return None


def _local_minute(item: Mapping[str, Any], timezone: str) -> int | None:
    value = item.get("starts_local")
    if value:
        local = datetime.fromisoformat(str(value))
    elif item.get("starts_at"):
        local = (
            datetime.fromisoformat(str(item["starts_at"]))
            .astimezone(ZoneInfo(timezone))
            .replace(tzinfo=None)
        )
    else:
        return None
    return local.hour * 60 + local.minute


def _title_matches(item: Mapping[str, Any], terms: list[str]) -> bool:
    title = str(item.get("title") or "").casefold()
    ignored = {"the", "at", "on", "as", "is", "my", "our", "this"}
    return any(
        any(word in title for word in re.findall(r"[a-z0-9]+", term) if word not in ignored)
        for term in terms
    )


def _local_end(item: Mapping[str, Any], timezone: str) -> datetime | None:
    value = item.get("ends_local")
    if value:
        try:
            return datetime.fromisoformat(str(value))
        except ValueError:
            return None
    value = item.get("ends_at")
    if value:
        try:
            return (
                datetime.fromisoformat(str(value))
                .astimezone(ZoneInfo(timezone))
                .replace(tzinfo=None)
            )
        except (TypeError, ValueError):
            return None
    return None


def _walking_heavy(item: Mapping[str, Any]) -> bool:
    mode = str(item.get("travel_mode") or "").casefold()
    duration = item.get("walking_minutes")
    if duration is not None:
        try:
            # A known short walk is evidence that this item is unaffected by a
            # broad fatigue request, even when its title says "walk".
            return float(duration) > 15
        except (TypeError, ValueError):
            pass
    searchable = " ".join(
        str(item.get(key) or "") for key in ("title", "kind", "location", "note")
    ).casefold()
    explicit = bool(re.search(r"\b(?:walk|walking|hike|hiking|trek|trekking)\b", searchable))
    if explicit:
        return True
    if mode != "walking":
        return False
    duration = item.get("travel_minutes")
    if duration is not None:
        try:
            return float(duration) > 15
        except (TypeError, ValueError):
            pass
    # A walking mode without a duration remains a candidate, with the
    # uncertainty carried by the downstream route evidence.
    return True


def _weather_sensitive(item: Mapping[str, Any]) -> bool:
    """Use explicit outdoor metadata first, then conservative title evidence."""

    sources: list[Mapping[str, Any]] = [item]
    provenance = item.get("provenance")
    if isinstance(provenance, Mapping):
        sources.append(provenance)
    for source in sources:
        for key in ("weather_sensitive", "outdoor"):
            value = source.get(key)
            if isinstance(value, bool):
                return value
    if str(item.get("travel_mode") or "").casefold() == "walking":
        try:
            duration = item.get("walking_minutes", item.get("travel_minutes"))
            if duration is not None and float(duration) > 15:
                return True
        except (TypeError, ValueError):
            pass
    searchable = " ".join(
        str(item.get(key) or "")
        for key in ("title", "kind", "location", "note", "description", "categories")
    ).casefold()
    return bool(
        re.search(
            r"\b(?:outdoor|outdoors|park|garden|beach|viewpoint|hike|hiking|trek|"
            r"walk|walking|bike|biking|ski|nature|boat|boat ride)\b",
            searchable,
        )
    )


def _normalize_weather_condition(value: Any) -> str:
    text = str(value or "").casefold()
    if re.search(r"\b(?:storm|stormy|thunder|thunderstorm)\b", text):
        return "storm"
    if re.search(r"\b(?:snow|snowing|snowy|sleet)\b", text):
        return "snow"
    if re.search(r"\b(?:wind|windy)\b", text):
        return "wind"
    if re.search(r"\b(?:heat|hot|heatwave|heat wave)\b", text):
        return "heat"
    if re.search(r"\b(?:clear|clear sky|sunny|fair)\b", text):
        return "clear"
    if re.search(r"\b(?:rain|raining|rainy|drizzle|shower)\b", text):
        return "rain"
    if re.search(r"\bweather\s+(?:delay|change|changed|shift|hit)\b", text):
        return "weather_delay"
    return "unknown"


def _weather_evidence(
    intent: ReplanIntent,
    provided: ReplanWeatherEvidence | WeatherForecast | Mapping[str, Any] | None = None,
    *,
    target_date: date | str | None = None,
) -> ReplanWeatherEvidence | None:
    """Project user/provider weather into a small, non-provider-specific record."""

    provider_value: Mapping[str, Any] | None = None
    if isinstance(provided, ReplanWeatherEvidence):
        if provided.target_date is None and target_date is not None:
            try:
                normalized_target = (
                    date.fromisoformat(target_date) if isinstance(target_date, str) else target_date
                )
            except ValueError:
                normalized_target = None
            return provided.model_copy(update={"target_date": normalized_target})
        return provided
    if isinstance(provided, WeatherForecast):
        provider_value = provided.model_dump(mode="json")
    elif isinstance(provided, Mapping):
        provider_value = provided
    provider_condition = (
        _normalize_weather_condition(
            (provider_value or {}).get("summary") or (provider_value or {}).get("condition")
        )
        if provider_value
        else None
    )
    condition = intent.weather_change or provider_condition
    if condition is None or condition == "unknown":
        return None
    probability = (provider_value or {}).get("precipitation_probability")
    if probability is None:
        probability = (provider_value or {}).get("rain_probability_percent")
        if isinstance(probability, (int, float)) and not isinstance(probability, bool):
            probability = probability / 100 if probability > 1 else probability
    if not isinstance(probability, (int, float)) or isinstance(probability, bool):
        probability = None
    forecast_at = (provider_value or {}).get("forecast_at")
    if isinstance(forecast_at, str):
        try:
            forecast_at = datetime.fromisoformat(forecast_at)
        except ValueError:
            forecast_at = None
    if not isinstance(forecast_at, datetime):
        forecast_at = None
    fetched_at = (provider_value or {}).get("fetched_at")
    if isinstance(fetched_at, str):
        try:
            fetched_at = datetime.fromisoformat(fetched_at)
        except ValueError:
            fetched_at = None
    if not isinstance(fetched_at, datetime):
        fetched_at = None
    if isinstance(target_date, str):
        try:
            target_date = date.fromisoformat(target_date)
        except ValueError:
            target_date = None
    if not isinstance(target_date, date):
        target_date = None
    return ReplanWeatherEvidence(
        condition=condition,
        source="user_report"
        if intent.weather_change
        else str((provider_value or {}).get("source") or "weather_provider"),
        authority="user_report" if intent.weather_change else "provider",
        confidence=0.65 if intent.weather_change else 0.85,
        target_date=target_date,
        precipitation_probability=probability,
        provider_condition=provider_condition if intent.weather_change and provider_value else None,
        forecast_at=forecast_at,
        fetched_at=fetched_at,
    )


def _poor_weather(evidence: ReplanWeatherEvidence | Mapping[str, Any] | None) -> bool:
    if evidence is None:
        return False
    condition = (
        evidence.condition
        if isinstance(evidence, ReplanWeatherEvidence)
        else evidence.get("condition")
    )
    return condition in {"rain", "storm", "snow", "wind", "heat", "weather_delay"}


def _forecast_covers_target(
    forecast: WeatherForecast,
    target_date: date | None,
    *,
    target_at: datetime | None = None,
) -> bool:
    """Reject provider fallbacks that silently return another day's weather."""

    if target_date is None:
        return True
    daily_dates = {item.date for item in forecast.daily_forecasts}
    if daily_dates:
        return target_date in daily_dates
    zone = ZoneInfo("UTC")
    if forecast.location and forecast.location.timezone:
        try:
            zone = ZoneInfo(forecast.location.timezone)
        except ZoneInfoNotFoundError:
            pass
    hourly_dates = {item.timestamp.astimezone(zone).date() for item in forecast.hourly_forecasts}
    if hourly_dates:
        if target_date not in hourly_dates:
            return False
        if target_at is None:
            return True
        nearest = min(
            abs(item.timestamp - target_at.astimezone(UTC)) for item in forecast.hourly_forecasts
        )
        return nearest <= timedelta(hours=3)
    observed = forecast.forecast_at.astimezone(zone).date()
    return observed == target_date


async def fetch_replan_weather(
    coordinator: Any,
    view: Mapping[str, Any],
    data: ReplanInput,
    *,
    intent: ReplanIntent | None = None,
    now: datetime | None = None,
) -> WeatherForecast | None:
    """Best-effort provider refresh across location and coordinate capabilities."""

    parsed = intent or parse_replan_request(data.text)
    if parsed is None or not parsed.weather_change:
        return None
    current = now or datetime.now(UTC)
    resolved_day = _resolve_day(view, parsed, current, data.day)
    target_date = date.fromisoformat(resolved_day) if resolved_day else data.day
    getter = getattr(coordinator, "get_weather", None)
    trip = view.get("trip")
    timezone = str((trip or {}).get("timezone") or "UTC") if isinstance(trip, Mapping) else "UTC"
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    location = trip.get("destination") if isinstance(trip, Mapping) else None
    if target_date is None and isinstance(trip, Mapping):
        try:
            target_date = date.fromisoformat(str(trip.get("starts_on")))
        except (TypeError, ValueError):
            target_date = None
    if callable(getter) and isinstance(location, str) and location.strip():
        try:
            result = await getter(location, date=target_date, days=1)
        except Exception:
            result = None
        if isinstance(result, WeatherForecast) and _forecast_covers_target(
            result,
            target_date,
            target_at=(
                datetime.combine(target_date, datetime.min.time(), tzinfo=zone).astimezone(UTC)
                if target_date
                else None
            ),
        ):
            return result

    provider = getattr(getattr(coordinator, "provider_registry", None), "weather", None)
    forecast = getattr(provider, "forecast", None)
    if not callable(forecast):
        return None
    target_at = datetime.combine(
        target_date or current.astimezone(zone).date(), datetime.min.time(), tzinfo=zone
    ).astimezone(UTC)
    for item in view.get("items") or []:
        if not isinstance(item, Mapping):
            continue
        try:
            if target_date is not None and _local_day(item, timezone) != target_date.isoformat():
                continue
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            continue
        try:
            latitude, longitude = float(item.get("latitude")), float(item.get("longitude"))
        except (TypeError, ValueError):
            continue
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            continue
        try:
            result = await forecast(latitude, longitude, at=target_at)
        except Exception:
            continue
        if isinstance(result, WeatherForecast) and _forecast_covers_target(
            result, target_date, target_at=target_at
        ):
            return result
    return None


def _option_matches_terms(option: Mapping[str, Any], terms: list[str]) -> bool:
    searchable = " ".join(
        str(option.get(key) or "")
        for key in ("title", "kind", "location", "description", "reason", "cuisines", "categories")
    ).casefold()
    return any(
        all(word in searchable for word in re.findall(r"[a-z0-9]+", term)) for term in terms if term
    )


def _travel_unverified(source: Any) -> bool:
    value = str(source or "")
    return value in {"unknown_transfer", "unverified"} or value.startswith("estimated_")


def _meal_window(intent: ReplanIntent) -> tuple[int, int] | None:
    """A meal's scope is independent of an explicit walking period in the same message."""
    text = intent.raw.casefold()
    if re.search(r"\b(?:tonight|(?:for|at|around)\s+dinner)\b", text):
        return 1020, 1440
    if re.search(r"\b(?:for|at|around)\s+lunch\b", text):
        return 660, 960
    if re.search(r"\b(?:for|at|around)\s+breakfast\b", text):
        return 360, 660
    if intent.window_start is not None:
        return intent.window_start, intent.window_end or 1440
    return None


def _target_meal_matches(
    item: Mapping[str, Any], intent: ReplanIntent, item_minute: int | None
) -> bool:
    """Limit a food target to its requested meal window when one is explicit."""

    if intent.requested_minute is not None:
        return item_minute is not None and abs(item_minute - intent.requested_minute) <= 90
    window = _meal_window(intent)
    if window is not None:
        return item_minute is not None and window[0] <= item_minute < window[1]
    return True


def _preference_state(intent: ReplanIntent) -> list[ReplanPreference]:
    preferences: list[ReplanPreference] = []

    def add(key: str, value: str, strength: Literal["hard", "strong", "soft"]):
        preferences.append(
            ReplanPreference(
                key=key,
                value=value,
                strength=strength,
                scope="request",
                source="user_request",
            )
        )

    if intent.tired:
        add("energy", "tired", "strong")
    if intent.less_walking:
        add("walking", "avoid", "hard")
    if intent.cheaper:
        add("budget", "lower", "strong")
    if intent.running_late:
        add("timing", "running_late", "strong")
    if intent.running_early:
        add("timing", "running_early", "strong")
    for term in intent.target_terms:
        add("target", term, "strong")
    if intent.requested_minute is not None:
        add(
            "local_time",
            f"{intent.requested_minute // 60:02d}:{intent.requested_minute % 60:02d}",
            "strong",
        )
    for term in intent.preserve_terms:
        add("preserve", term, "hard")
    if intent.unexpected_spend:
        add("unexpected_spend", intent.unexpected_spend, "soft")
    return preferences


def _decision_dependencies(intent: ReplanIntent) -> list[str]:
    dependencies = []
    if intent.weather_change:
        dependencies.append("context:weather")
    if intent.tired:
        dependencies.append("preference:energy")
    if intent.less_walking:
        dependencies.append("preference:walking")
    if intent.cheaper:
        dependencies.append("preference:budget")
    if intent.running_late:
        dependencies.append("preference:timing")
    if intent.running_early:
        dependencies.append("preference:timing")
    if intent.target_terms:
        dependencies.append("preference:target")
    if intent.requested_minute is not None:
        dependencies.append("preference:local_time")
    if intent.preserve_terms:
        dependencies.append("constraint:preserve")
    return dependencies


def _item_dependency_names(reason: str, intent: ReplanIntent) -> list[str]:
    """Return only the request dependencies that explain one item decision."""

    if reason == "walking_constraint":
        return [
            dependency
            for dependency, enabled in (
                ("preference:energy", intent.tired),
                ("preference:walking", intent.less_walking),
            )
            if enabled
        ]
    if reason == "weather_constraint":
        return [
            dependency
            for dependency, enabled in (
                ("context:weather", bool(intent.weather_change)),
                ("preference:energy", intent.tired),
                ("preference:walking", intent.less_walking),
            )
            if enabled
        ]
    if reason == "target_meal":
        return [
            dependency
            for dependency, enabled in (
                ("preference:target", bool(intent.target_terms)),
                ("preference:local_time", intent.requested_minute is not None),
            )
            if enabled
        ]
    if reason == "requested_meal_time":
        return ["preference:local_time"]
    if reason == "budget_preference":
        return ["preference:budget"]
    if reason == "downstream_timing":
        return ["preference:timing"]
    if reason == "requested_window":
        return ["constraint:window"]
    return []


def _item_decisions(
    view, day: str, intent: ReplanIntent, now: datetime
) -> list[ReplanItemDecision]:
    timezone = view["trip"]["timezone"]
    local_now = now.astimezone(ZoneInfo(timezone)).replace(tzinfo=None)
    decisions: list[ReplanItemDecision] = []
    for item in view["items"]:
        if _local_day(item, timezone) != day or item.get("status") == "cancelled":
            continue
        item_id = str(item.get("id") or "")
        if not item_id:
            continue
        fixed = (
            not item.get("editable")
            or item.get("status") == "booked"
            or item.get("kind") == "flight"
        )
        start = None
        if item.get("starts_local"):
            try:
                start = datetime.fromisoformat(str(item["starts_local"]))
            except ValueError:
                pass
        item_minute = _local_minute(item, timezone)
        end = _local_end(item, timezone)
        if item.get("status") in {"completed", "in_progress"}:
            decisions.append(
                ReplanItemDecision(
                    item_id=item_id,
                    decision="preserved",
                    reason=str(item["status"]),
                    dependencies=["item:status"],
                )
            )
            continue
        if start and start <= local_now:
            if end and end > local_now:
                reason = "in_progress"
            else:
                reason = "completed"
            decisions.append(
                ReplanItemDecision(
                    item_id=item_id,
                    decision="preserved",
                    reason=reason,
                    dependencies=["item:time"],
                )
            )
            continue
        if fixed:
            reason = "fixed_commitment"
            if (
                intent.target_terms
                and item.get("kind") == "dining"
                and _target_meal_matches(item, intent, item_minute)
            ):
                reason = "fixed_commitment_requested_target_unavailable"
            decisions.append(
                ReplanItemDecision(
                    item_id=item_id,
                    decision="preserved",
                    reason=reason,
                    dependencies=["item:commitment"],
                )
            )
            continue
        if _title_matches(item, intent.preserve_terms):
            decisions.append(
                ReplanItemDecision(
                    item_id=item_id,
                    decision="preserved",
                    reason="explicitly_preserved",
                    dependencies=["constraint:preserve"],
                )
            )
            continue

        in_window = (
            intent.window_start is None
            or item_minute is None
            or intent.window_start <= item_minute < (intent.window_end or 1440)
        )
        reasons: list[tuple[str, str]] = []
        if (intent.tired or intent.less_walking) and _walking_heavy(item):
            reasons.append(("walking_constraint", "preference:walking"))
        if intent.weather_change and _weather_sensitive(item):
            reasons.append(("weather_constraint", "context:weather"))
        target_meal_matches = _target_meal_matches(item, intent, item_minute)
        if intent.target_terms and item.get("kind") == "dining" and target_meal_matches:
            reasons.append(("target_meal", "preference:target"))
        if (
            intent.requested_minute is not None
            and item.get("kind") == "dining"
            and target_meal_matches
        ):
            reasons.append(("requested_meal_time", "preference:local_time"))
        if intent.cheaper and item.get("kind") in {"dining", "activity"}:
            reasons.append(("budget_preference", "preference:budget"))
        if intent.running_late and start and start >= local_now:
            reasons.append(("downstream_timing", "preference:timing"))
        if (
            not reasons
            and intent.window_start is not None
            and in_window
            and not any(
                (
                    intent.tired,
                    intent.less_walking,
                    intent.cheaper,
                    intent.running_late,
                    intent.running_early,
                    intent.weather_change,
                    intent.target_terms,
                    intent.requested_minute is not None,
                )
            )
        ):
            reasons.append(("requested_window", "constraint:window"))
        if reasons:
            reason, _ = reasons[0]
            meal_reason = reason in {"target_meal", "requested_meal_time"}
            separate_meal_scope = bool(
                intent.target_terms
                and not re.search(r"\b(?:morning|afternoon|evening)\b", intent.raw.casefold())
            )
            window_required = not meal_reason and not (
                reason == "walking_constraint" and separate_meal_scope
            )
            if window_required and not in_window:
                reasons = []
        if reasons:
            decisions.append(
                ReplanItemDecision(
                    item_id=item_id,
                    decision="affected",
                    reason=reason,
                    dependencies=list(
                        dict.fromkeys(
                            [
                                *_item_dependency_names(reason, intent),
                                *(dependency for _, dependency in reasons),
                            ]
                        )
                    ),
                )
            )
        else:
            decisions.append(
                ReplanItemDecision(
                    item_id=item_id,
                    decision="unaffected",
                    reason="no_changed_dependency",
                    dependencies=[],
                )
            )
    return decisions


def _state_changes(
    view,
    day: str,
    intent: ReplanIntent,
    now: datetime,
    weather: ReplanWeatherEvidence | WeatherForecast | Mapping[str, Any] | None = None,
) -> tuple[ReplanStateChanges, ReplanDecisionMetadata]:
    decisions = _item_decisions(view, day, intent, now)
    affected = [item for item in decisions if item.decision == "affected"]
    unaffected = [item for item in decisions if item.decision == "unaffected"]
    preserved = [item for item in decisions if item.decision == "preserved"]
    unsatisfied = [
        item for item in preserved if item.reason == "fixed_commitment_requested_target_unavailable"
    ]
    unsupported = []
    if intent.unexpected_spend:
        unsupported.append("unexpected_spend_requires_budget_policy")
    if intent.running_early:
        unsupported.append("running_early_requires_forward_schedule_policy")
    state = ReplanStateChanges(
        preferences=_preference_state(intent),
        weather=_weather_evidence(intent, weather, target_date=day),
        affected=affected,
        unaffected=unaffected,
        preserved=preserved,
        unsatisfied=unsatisfied,
        unsupported=unsupported,
    )
    metadata = ReplanDecisionMetadata(
        dependencies=_decision_dependencies(intent),
        decisions_evaluated=len(decisions),
        decisions_invalidated=len(affected),
        decisions_preserved=len(unaffected) + len(preserved),
        decisions=decisions,
    )
    return state, metadata


def _resolve_day(view, intent: ReplanIntent, now: datetime, requested: date | None) -> str | None:
    days = trip_days(view)
    if requested:
        return requested.isoformat() if requested.isoformat() in days else None
    timezone = view["trip"]["timezone"]
    local_now = now.astimezone(ZoneInfo(timezone)).date()
    if intent.day_hint == "today":
        return local_now.isoformat() if local_now.isoformat() in days else None
    if intent.day_hint == "tomorrow":
        target = local_now + timedelta(days=1)
        return target.isoformat() if target.isoformat() in days else None
    if intent.day_hint and re.fullmatch(r"\d{4}-\d{2}-\d{2}", intent.day_hint):
        return intent.day_hint if intent.day_hint in days else None
    if intent.day_hint:
        matches = [
            day
            for day in days
            if date.fromisoformat(day).strftime("%A").casefold() == intent.day_hint
        ]
        if len(matches) == 1:
            return matches[0]
        future = [day for day in matches if date.fromisoformat(day) >= local_now]
        if len(future) == 1:
            return future[0]
    future_items = [
        item
        for item in view["items"]
        if item.get("editable")
        and item.get("status") not in {"booked", "cancelled"}
        and item.get("starts_local")
        and item["starts_local"]
        >= now.astimezone(ZoneInfo(timezone)).replace(tzinfo=None).isoformat(timespec="minutes")
    ]
    item_days = sorted(
        {item["starts_local"][:10] for item in future_items if item["starts_local"][:10] in days}
    )
    if len(item_days) == 1:
        return item_days[0]
    if local_now.isoformat() in days:
        return local_now.isoformat()
    return next((day for day in days if date.fromisoformat(day) >= local_now), days[0])


def _affected_items(
    view, day: str, intent: ReplanIntent, now: datetime
) -> tuple[list[dict], list[dict]]:
    decisions = _item_decisions(view, day, intent, now)
    by_id = {str(item.get("id")): item for item in view["items"]}
    affected = [by_id[item.item_id] for item in decisions if item.decision == "affected"]
    preserved = [by_id[item.item_id] for item in decisions if item.decision != "affected"]
    return affected, preserved


def _clock(day: str, minute: int) -> str:
    minute = max(0, min(1439, minute))
    return f"{day}T{minute // 60:02d}:{minute % 60:02d}"


def _day_view(
    view,
    day: str,
    preserved: list[dict],
    intent: ReplanIntent,
    now: datetime,
    timezone: str | None = None,
) -> dict[str, Any]:
    bounded = list(preserved)
    timezone = timezone or view["trip"]["timezone"]
    local_now = now.astimezone(ZoneInfo(timezone))
    start = intent.window_start
    end = intent.window_end
    if intent.requested_minute is not None:
        start = max(start or 0, intent.requested_minute)
        # Meal options use a one-hour deterministic visit estimate. The narrow
        # window keeps a requested local clock from drifting to another meal slot.
        end = min(end or 1440, intent.requested_minute + 90)
    if local_now.date().isoformat() == day:
        start = max(start or 0, local_now.hour * 60 + local_now.minute)
    if start:
        bounded.append(
            {
                "id": "replan-window-before",
                "title": "Replan window start",
                "kind": "transit",
                "status": "booked",
                "editable": False,
                "starts_local": _clock(day, 0),
                "ends_local": _clock(day, max(0, start - 30)),
            }
        )
    if end is not None and end < 1440:
        bounded.append(
            {
                "id": "replan-window-after",
                "title": "Replan window end",
                "kind": "transit",
                "status": "booked",
                "editable": False,
                "starts_local": _clock(day, min(1439, end + 30)),
                "ends_local": _clock(day, 1439),
            }
        )
    return {
        "trip": {**view["trip"], "starts_on": day, "ends_on": day},
        "items": bounded,
    }


def _preferences(
    base: Mapping[str, Any], intent: ReplanIntent, variant: str
) -> SightseeingPreferences:
    preferences = SightseeingPreferences(**dict(base))
    updates: dict[str, Any] = {}
    if intent.tired or intent.less_walking:
        updates.update(
            max_walk_minutes=min(preferences.max_walk_minutes, 15),
            walking_style="clustered",
            metro_preference="hot_tired",
        )
    if intent.target_terms:
        meal_window = _meal_window(intent)
        dinner_target = (meal_window is not None and meal_window[0] >= 1020) or (
            intent.requested_minute is not None and intent.requested_minute >= 1020
        )
        updates.update(
            food_preferences=" ".join(intent.target_terms)[:200],
            meal_slots=["dinner" if dinner_target else "lunch"],
        )
    if intent.running_late:
        updates["stops_per_day"] = max(1, preferences.stops_per_day - 1)
    if variant == "lighter":
        updates["stops_per_day"] = max(1, preferences.stops_per_day - 1)
    if variant == "transit":
        updates.update(transport_mode="transit", metro_preference="time_saver")
    return preferences.model_copy(update=updates)


def _candidate_options(
    options: list[Mapping[str, Any]], intent: ReplanIntent
) -> list[dict[str, Any]]:
    values = [dict(option) for option in options if isinstance(option, Mapping)]
    if intent.cheaper:
        values = [
            option
            for option in values
            if not isinstance(option.get("price_level"), int) or option["price_level"] <= 2
        ]
    if intent.target_terms:
        values.sort(key=lambda option: not _option_matches_terms(option, intent.target_terms))
    if intent.weather_change:
        # Prefer known indoor places and leave unknown metadata available with
        # an explicit uncertainty rather than inventing a weather classification.
        values.sort(key=lambda option: _weather_sensitive(option))
    return values


def _plan_for_stop(
    option: Mapping[str, Any],
    stop: Mapping[str, Any],
    *,
    day: str,
    draft: Mapping[str, Any],
    timezone: str,
    proposal_id: str,
) -> dict[str, Any]:
    starts = datetime.fromisoformat(str(stop["starts_local"]))
    duration = int(stop.get("visit_minutes") or 0)
    if duration < 1:
        raise ValueError("A replan option has no valid visit duration.")
    kind = option.get("kind") if option.get("kind") in {"dining", "activity"} else "activity"
    source_url = str(option.get("source_url") or "")
    if not source_url.startswith("https://"):
        raise ValueError("A replan option is missing a safe source.")
    note = str(option.get("reason") or "")
    if stop.get("hours_status") == "unknown":
        note = (note + " Opening hours need checking for this date.").strip()
    if _travel_unverified(stop.get("travel_source")):
        note = (note + " Travel time is an estimate until you confirm the route.").strip()
    option_provenance = option.get("provenance")
    if not isinstance(option_provenance, Mapping):
        option_provenance = {}
    return PlanInput(
        title=str(option.get("title") or "Suggested stop")[:200],
        kind=kind,
        status="planned",
        location=str(option.get("location") or "")[:300],
        place_id=str(option.get("place_id")) if option.get("place_id") else None,
        latitude=option.get("latitude"),
        longitude=option.get("longitude"),
        starts_local=starts,
        duration_minutes=duration,
        travel_minutes=stop.get("travel_minutes"),
        travel_mode=stop.get("travel_mode"),
        travel_source=stop.get("travel_source"),
        timezone=timezone,
        note=note[:1000],
        provenance={
            "schema": "itinerary-replan-provenance.v1",
            "source": draft.get("source", "frozen_itinerary_draft"),
            "draft_id": draft.get("draft_id") or draft.get("id"),
            "draft_version": draft.get("version"),
            "proposal_id": proposal_id,
            "source_url": source_url,
            "source_title": option.get("source_title"),
            "canonical_place_id": option.get("canonical_place_id"),
            "provider": option_provenance.get("provider"),
            "provider_id": option_provenance.get("provider_id"),
            "recommendation_request_id": option_provenance.get("recommendation_request_id"),
            "verification_level": option.get("verification_level", "unknown"),
            "hours_status": stop.get("hours_status", "unknown"),
            "travel_source": stop.get("travel_source", "unknown_transfer"),
            "weather_sensitive": _weather_sensitive(option),
            "weather_fit": (
                "indoor"
                if option.get("outdoor") is False
                else "outdoor"
                if _weather_sensitive(option)
                else "unknown"
            ),
        },
    ).model_dump(mode="json")


def _option_signature(plans: list[Mapping[str, Any]]) -> tuple:
    return tuple(
        (plan.get("title"), plan.get("starts_local"), plan.get("travel_mode")) for plan in plans
    )


def _option_summary(
    variant: str,
    plans: list[Mapping[str, Any]],
    affected: list[Mapping[str, Any]],
    intent: ReplanIntent,
) -> str:
    names = ", ".join(str(plan["title"]) for plan in plans) or "no replacement stops"
    if variant == "lighter" or intent.tired or intent.less_walking:
        lead = "Shorter walking and more breathing room"
    elif variant == "transit":
        lead = "Transit sooner between stops"
    elif intent.cheaper:
        lead = "Lower reported price tiers where available"
    else:
        lead = "A nearby sourced reset"
    return f"{lead}: {names}."


def _source_urls(plans: list[Mapping[str, Any]]) -> list[str]:
    return list(
        dict.fromkeys(
            plan.get("provenance", {}).get("source_url")
            for plan in plans
            if plan.get("provenance", {}).get("source_url")
        )
    )


def _question_option(
    conversation: Conversation,
    trip_id: UUID,
    user_id: UUID,
    option_id: UUID,
    now: datetime,
):
    results = (conversation.metadata_json or {}).get("itinerary_ask_results")
    trip_results = results.get(str(trip_id)) if isinstance(results, Mapping) else None
    question = trip_results.get(str(user_id)) if isinstance(trip_results, Mapping) else None
    if (
        not isinstance(question, Mapping)
        or question.get("trip_id") != str(trip_id)
        or question.get("user_id") != str(user_id)
    ):
        raise ValueError("Ask a fresh question about this trip before fitting a place in.")
    try:
        expires_at = datetime.fromisoformat(question["expires_at"])
        question_revision = datetime.fromisoformat(question["input_revision"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "These answers are no longer available. Ask again for fresh options."
        ) from exc
    if expires_at.tzinfo is None or expires_at <= now:
        raise ValueError("These answers expired. Ask again for fresh options.")
    if question_revision.tzinfo is None:
        raise ValueError("These answers are no longer available. Ask again for fresh options.")
    options = question.get("options")
    matches = (
        [
            item
            for item in options
            if isinstance(item, Mapping) and item.get("option_id") == str(option_id)
        ]
        if isinstance(options, list)
        else []
    )
    if len(matches) != 1:
        raise ValueError("Choose a current place from Ask VAYCA first.")
    return dict(matches[0]), dict(question), question_revision


def _selected_place_proposal(
    conversation: Conversation,
    *,
    user_id: UUID,
    trip_id: UUID,
    view: Mapping[str, Any],
    data: ReplanInput,
    intent: ReplanIntent,
    day: str,
    weather_evidence,
    now: datetime,
) -> dict[str, Any]:
    if data.selected_option_id is None:
        raise ValueError("Choose a current place from Ask VAYCA first.")
    option, question, question_revision = _question_option(
        conversation, trip_id, user_id, data.selected_option_id, now
    )
    current_revision = view["trip"].get("revision")
    try:
        current_revision = datetime.fromisoformat(str(current_revision))
    except (TypeError, ValueError) as exc:
        raise PlanConflict(
            "Your itinerary changed after that search. Ask again for fresh options."
        ) from exc
    if not _same_instant(current_revision, question_revision):
        raise PlanConflict("Your itinerary changed after that search. Ask again for fresh options.")
    if option.get("latitude") is None or option.get("longitude") is None:
        raise ValueError("I couldn't check a free time for this place. Try another sourced option.")
    destination = view["trip"].get("destination")
    if not destination or not in_destination_or_day_trip(
        option, destination, allow_day_trips=False
    ):
        raise ValueError("That place is outside this trip's destination. Ask for a closer option.")

    metadata = conversation.metadata_json or {}
    drafts = metadata.get("itinerary_drafts")
    draft = drafts.get(str(trip_id)) if isinstance(drafts, Mapping) else None
    itinerary = draft.get("itinerary") if isinstance(draft, Mapping) else None
    raw_preferences = itinerary.get("preferences") if isinstance(itinerary, Mapping) else None
    if isinstance(raw_preferences, Mapping):
        try:
            preferences = SightseeingPreferences.model_validate(raw_preferences)
        except ValueError as exc:
            raise ValueError(
                "I couldn't read this trip's day preferences. Refresh the plan and try again."
            ) from exc
    else:
        # ponytail: default only when no draft exists; otherwise use saved trip preferences.
        preferences = SightseeingPreferences(famous_share=0.5, stops_per_day=6)
    if option.get("kind") == "dining" and not preferences.include_meals:
        preferences = preferences.model_copy(update={"food_preferences": "selected place"})

    target = None
    if data.target_item_id is not None:
        target = next(
            (item for item in view.get("items", []) if item.get("id") == str(data.target_item_id)),
            None,
        )
        if (
            target is None
            or not target.get("editable")
            or target.get("kind") == "flight"
            or target.get("status") != "planned"
            or _local_day(target, view["trip"]["timezone"]) != day
            or not target.get("starts_local")
        ):
            raise ValueError("Choose a future planned stop that can be replaced.")
        target_start = datetime.fromisoformat(str(target["starts_local"]))
        target_zone = ZoneInfo(target.get("timezone") or view["trip"]["timezone"])
        local_now = now.astimezone(target_zone).replace(tzinfo=None)
        if target_start <= local_now:
            raise ValueError("Only a future stop can be replaced.")
        target_end = _local_end(target, view["trip"]["timezone"])
        if target_end is None:
            target_end = target_start + timedelta(minutes=int(target.get("duration_minutes") or 60))
        if target_end <= target_start or target_end.date() != target_start.date():
            raise ValueError("Choose a stop with a single-day time slot to replace.")
        slot_start = target_start.hour * 60 + target_start.minute
        slot_end = target_end.hour * 60 + target_end.minute
        intent = intent.model_copy(update={"window_start": slot_start, "window_end": slot_end})

    preserved = [
        item
        for item in view.get("items", [])
        if item.get("status") != "cancelled"
        and (target is None or item.get("id") != target.get("id"))
    ]
    day_view = _day_view(view, day, preserved, intent, now)
    schedule_result = build_day_draft([option], day_view, preferences)
    record = next(
        (item for item in schedule_result.get("days", []) if item.get("date") == day), None
    )
    day_timezone = (record or {}).get("timezone")
    if day_timezone and day_timezone != view["trip"]["timezone"]:
        day_view = _day_view(view, day, preserved, intent, now, timezone=day_timezone)
        schedule_result = build_day_draft([option], day_view, preferences)
        record = next(
            (item for item in schedule_result.get("days", []) if item.get("date") == day), None
        )
    stop = next(
        (item for item in (record or {}).get("schedule", []) if item.get("option_index") == 0),
        None,
    )
    if stop is None:
        raise ValueError(
            "I couldn't fit this place around your saved plans that day. "
            "Choose another day or adjust your day first."
        )

    proposal_id = str(uuid4())
    plan = _plan_for_stop(
        option,
        stop,
        day=day,
        draft={
            "source": "read_only_question",
        },
        timezone=str(stop.get("timezone") or view["trip"]["timezone"]),
        proposal_id=proposal_id,
    )
    plan["provenance"].update(
        {
            "question_request_id": question.get("request_id"),
            "recommendation_request_id": ((question.get("recommendation") or {}).get("request_id")),
            "selected_option_id": str(data.selected_option_id),
        }
    )
    preserved_ids = [str(item["id"]) for item in preserved if item.get("id")]
    preserved_decisions = [
        ReplanItemDecision(
            item_id=str(item["id"]),
            decision="preserved",
            reason=(
                "preserved_during_selected_place_replacement"
                if target
                else "selected_place_added_without_replacing_existing_plan"
            ),
        )
        for item in preserved
        if item.get("id")
    ]
    affected_decisions = (
        [
            ReplanItemDecision(
                item_id=str(target["id"]),
                decision="affected",
                reason="traveler_selected_stop_for_replacement",
                dependencies=["constraint:explicit_replacement_target"],
            )
        ]
        if target
        else []
    )
    state_changes = ReplanStateChanges(
        preferences=_preference_state(intent),
        weather=weather_evidence,
        affected=affected_decisions,
        preserved=preserved_decisions,
    )
    decision_metadata = ReplanDecisionMetadata(
        dependencies=list(
            dict.fromkeys(
                [
                    *(["constraint:explicit_replacement_target"] if target else []),
                    *_decision_dependencies(intent),
                ]
            )
        ),
        decisions_evaluated=len(preserved_decisions) + len(affected_decisions),
        decisions_invalidated=len(affected_decisions),
        decisions_preserved=len(preserved_decisions),
        decisions=[*affected_decisions, *preserved_decisions],
    )
    option_title = str(option.get("title") or "Selected place")
    option_payload = {
        "id": "option-1",
        "title": (
            f"Replace {target['title']} with {option_title}" if target else f"Add {option_title}"
        ),
        "variant": "selected_place_replacement" if target else "selected_place",
        "summary": (
            f"Replace {target['title']} near its saved time with {option_title}."
            if target
            else f"Add {option_title} at the available time shown, while keeping your saved plans."
        ),
        "day": day,
        "plans": [plan],
        "changes": {
            "removed": [target["title"]] if target else [],
            "added": [plan["title"]],
            "preserved": [
                item["title"]
                for item in preserved
                if str(item.get("starts_local") or "").startswith(day)
            ],
        },
        "warnings": list((record or {}).get("warnings") or []),
        "uncertainties": [
            warning
            for warning in (
                "Opening hours are not confirmed for the date."
                if plan["provenance"].get("hours_status") == "unknown"
                else None,
                "Travel time is estimated until the route is checked."
                if _travel_unverified(plan["provenance"].get("travel_source"))
                else None,
            )
            if warning
        ],
        "source_urls": _source_urls([plan]),
    }
    proposal = {
        "schema": "itinerary-replan.v1",
        "kind": "recommendation_replacement" if target else "recommendation_addition",
        "proposal_id": proposal_id,
        "request_id": str(data.request_id),
        "question_request_id": question.get("request_id"),
        "trip_id": str(trip_id),
        "selected_option_id": str(data.selected_option_id),
        "target_item_id": str(target["id"]) if target else None,
        "status": "proposed",
        "input_revision": current_revision.isoformat(),
        "day": day,
        "request": intent.model_dump(mode="json"),
        "affected_item_ids": [str(target["id"])] if target else [],
        "preserved_item_ids": preserved_ids,
        "state_changes": state_changes.model_dump(mode="json", by_alias=True),
        "weather_evidence": weather_evidence.model_dump(mode="json")
        if weather_evidence is not None
        else None,
        "decision_metadata": decision_metadata.model_dump(mode="json", by_alias=True),
        "unsupported_intents": state_changes.unsupported,
        "options": [option_payload],
        "reason": None,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=2)).isoformat(),
    }
    conversation.metadata_json = {**metadata, "replan_proposal": proposal}
    return proposal


def _item_time_window(item: Mapping[str, Any], timezone: str) -> tuple[int, int] | None:
    start = _local_minute(item, timezone)
    if start is None:
        return None
    end = _local_end(item, timezone)
    end_minute = end.hour * 60 + end.minute if end else start + 60
    return max(0, start - 60), min(1440, end_minute + 60)


def _replacement_in_scope(
    stop: Mapping[str, Any],
    kind: str,
    affected: list[Mapping[str, Any]],
    intent: ReplanIntent,
    timezone: str,
) -> bool:
    minute = _local_minute(stop, timezone)
    if minute is None:
        return False
    if kind == "dining" and intent.target_terms:
        if intent.requested_minute is not None:
            return minute == intent.requested_minute
        window = _meal_window(intent)
        if window is not None:
            return window[0] <= minute < window[1]
    windows = [
        window
        for item in affected
        if (item.get("kind") if item.get("kind") in {"dining", "activity"} else "activity") == kind
        and (window := _item_time_window(item, timezone)) is not None
    ]
    return any(start <= minute < end for start, end in windows)


def _build_option(
    options: list[dict[str, Any]],
    view,
    preserved: list[dict],
    affected: list[dict],
    day: str,
    draft: Mapping[str, Any],
    intent: ReplanIntent,
    variant: str,
    proposal_id: str,
    now: datetime,
) -> dict[str, Any] | None:
    if not affected:
        return None
    preferences = _preferences(draft["itinerary"]["preferences"], intent, variant)
    # Keep the replacement budget tied to invalidated items while accounting for
    # preserved activities that the day scheduler counts against its capacity.
    # A preserved dinner must not consume the only replacement slot for a
    # walking item, but it also must not create extra replacement activities.
    preserved_occupancy = sum(
        item.get("kind")
        not in (
            {"hotel", "transit", "dining"} if preferences.include_meals else {"hotel", "transit"}
        )
        for item in preserved
    )
    preferences = preferences.model_copy(
        update={"stops_per_day": min(6, max(1, len(affected) + preserved_occupancy))}
    )
    itinerary = build_day_draft(options, _day_view(view, day, preserved, intent, now), preferences)
    record = next((item for item in itinerary["days"] if item["date"] == day), None)
    if record is None:
        return None
    timezone = view["trip"]["timezone"]
    local_now = now.astimezone(ZoneInfo(timezone)).replace(tzinfo=None)
    schedule = list(record.get("schedule") or [])
    required_target = bool(
        intent.target_terms and any(item.get("kind") == "dining" for item in affected)
    )
    if required_target and not any(
        type(stop.get("option_index")) is int
        and 0 <= stop["option_index"] < len(options)
        and options[stop["option_index"]].get("kind") == "dining"
        and _option_matches_terms(options[stop["option_index"]], intent.target_terms)
        for stop in schedule
    ):
        target_meals = [
            index
            for index, option in enumerate(options)
            if option.get("kind") == "dining" and _option_matches_terms(option, intent.target_terms)
        ]
        if target_meals:
            meal = fit_meal(
                options,
                target_meals,
                schedule,
                day,
                [item for item in preserved if item.get("status") != "cancelled"],
                timezone,
                preferences,
                preferences.meal_slots[0] if preferences.meal_slots else "lunch",
            )
            if meal and (
                intent.requested_minute is None
                or _local_minute(meal, timezone) == intent.requested_minute
            ):
                meal["timezone"] = timezone
                schedule.append(meal)
                schedule.sort(key=lambda stop: stop["starts_local"])
    limits: dict[str, int] = {}
    for item in affected:
        kind = str(item.get("kind") or "activity")
        limits[kind] = limits.get(kind, 0) + 1
    plans = []
    for stop in schedule:
        index = stop.get("option_index")
        if type(index) is not int or not 0 <= index < len(options):
            continue
        if datetime.fromisoformat(str(stop["starts_local"])) < local_now:
            continue
        option = options[index]
        if intent.weather_change and _weather_sensitive(option):
            continue
        kind = option.get("kind") if option.get("kind") in {"dining", "activity"} else "activity"
        if limits and not limits.get(kind):
            continue
        if (
            intent.target_terms
            and kind == "dining"
            and not _option_matches_terms(option, intent.target_terms)
        ):
            continue
        if not _replacement_in_scope(stop, kind, affected, intent, timezone):
            continue
        if intent.requested_minute is not None and kind == "dining":
            if _local_minute(stop, timezone) != intent.requested_minute:
                continue
        plans.append(
            _plan_for_stop(
                option,
                stop,
                day=day,
                draft=draft,
                timezone=timezone,
                proposal_id=proposal_id,
            )
        )
        limits[kind] = max(0, limits.get(kind, 0) - 1)
    has_target = any(
        plan.get("kind") == "dining" and _option_matches_terms(plan, intent.target_terms)
        for plan in plans
    )
    if required_target and not has_target:
        return None
    changes = {
        "removed": [item["title"] for item in affected],
        "added": [plan["title"] for plan in plans],
        "preserved": [item["title"] for item in preserved if item.get("starts_local")],
    }
    warnings = list(record.get("warnings") or [])
    unknowns = []
    if any(plan["provenance"].get("hours_status") == "unknown" for plan in plans):
        unknowns.append("Opening hours are not confirmed for the date.")
    if any(_travel_unverified(plan["provenance"].get("travel_source")) for plan in plans):
        unknowns.append("Travel time is estimated until the route is checked.")
    if intent.cheaper and not all(
        isinstance(options[index].get("price_level"), int) and options[index]["price_level"] <= 2
        for index in record.get("option_indices") or []
        if type(index) is int and 0 <= index < len(options)
    ):
        unknowns.append("Lower spend is unverified where the source has no price level.")
    if intent.weather_change and any(
        plan["provenance"].get("weather_fit") == "unknown" for plan in plans
    ):
        unknowns.append("Indoor status is not confirmed for every replacement.")
    return {
        "title": {
            "lighter": "Lighter afternoon",
            "transit": "Transit-first reset",
        }.get(variant, "Nearby reset"),
        "variant": variant,
        "summary": _option_summary(variant, plans, affected, intent),
        "day": day,
        "plans": plans,
        "changes": changes,
        "warnings": warnings,
        "uncertainties": unknowns,
        "source_urls": _source_urls(plans),
    }


@traced_execution("vayca.replan")
async def create_replan_proposal(
    repo,
    conversation: Conversation,
    *,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    view: Mapping[str, Any],
    data: ReplanInput,
    now: datetime | None = None,
    weather: ReplanWeatherEvidence | WeatherForecast | Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build and persist a short-lived proposal; this function never mutates TripItems."""

    intent = parse_replan_request(data.text)
    if intent is None:
        if data.selected_option_id is None:
            raise ValueError(
                "Tell me what changed, such as ‘I’m tired—make this afternoon easier’."
            )
        intent = ReplanIntent(raw=data.text)
    current = now or datetime.now(UTC)
    resolved_day = _resolve_day(view, intent, current, data.day)
    trip_weather = (
        view.get("trip", {}).get("weather_evidence")
        if isinstance(view.get("trip"), Mapping)
        else None
    )
    weather_evidence = _weather_evidence(intent, weather or trip_weather, target_date=resolved_day)
    if data.target_item_id is not None and data.selected_option_id is None:
        raise ValueError("Choose a sourced place from Ask VAYCA before replacing a stop.")
    existing = (conversation.metadata_json or {}).get("replan_proposal")
    if (
        isinstance(existing, Mapping)
        and existing.get("request_id") == str(data.request_id)
        and existing.get("input_revision") == view["trip"].get("revision")
        and existing.get("status") == "proposed"
    ):
        if (
            data.selected_option_id is not None
            and existing.get("selected_option_id") != str(data.selected_option_id)
        ) or existing.get("target_item_id") != (
            str(data.target_item_id) if data.target_item_id else None
        ):
            raise ValueError("A replan request ID was reused with different details.")
        return deepcopy(dict(existing))
    if data.selected_option_id is not None:
        if resolved_day is None:
            raise ValueError("Choose a trip day for this place.")
        proposal = _selected_place_proposal(
            conversation,
            user_id=user_id,
            trip_id=trip_id,
            view=view,
            data=data,
            intent=intent,
            day=resolved_day,
            weather_evidence=weather_evidence,
            now=current,
        )
        record_trace("context.update", state_changes=0)
        record_trace(
            "invalidation.resolve",
            decisions_evaluated=len(proposal["preserved_item_ids"])
            + len(proposal["affected_item_ids"]),
            decisions_invalidated=len(proposal["affected_item_ids"]),
            decisions_preserved=len(proposal["preserved_item_ids"]),
        )
        await repo.create_audit_log(
            tenant_id,
            actor_user_id=user_id,
            event_type="agent.plan_replan_proposed",
            entity_type="trip",
            entity_id=trip_id,
            details={
                "trip_id": str(trip_id),
                "proposal_id": proposal["proposal_id"],
                "request_id": str(data.request_id),
                "selected_option_id": str(data.selected_option_id),
                "question_request_id": proposal.get("question_request_id"),
                "day": resolved_day,
                "input_revision": view["trip"].get("revision"),
                "affected_item_ids": proposal["affected_item_ids"],
                "preserved_item_ids": proposal["preserved_item_ids"],
                "option_ids": [option["id"] for option in proposal["options"]],
                "operation": (
                    "recommendation_replacement"
                    if proposal["target_item_id"]
                    else "recommendation_addition"
                ),
                "provenance": {
                    "schema": "itinerary-replan-provenance.v1",
                    "selected_option_id": str(data.selected_option_id),
                    "target_item_id": proposal["target_item_id"],
                },
            },
        )
        return proposal
    draft = await get_or_freeze_draft(
        repo,
        conversation,
        tenant_id=tenant_id,
        actor_user_id=user_id,
        trip_id=trip_id,
        fallback=(conversation.metadata_json or {}).get("recommendation_options"),
    )
    if not draft or not isinstance(draft.get("itinerary"), Mapping):
        state_changes = ReplanStateChanges(
            preferences=_preference_state(intent), weather=weather_evidence
        )
        decision_metadata = ReplanDecisionMetadata(
            dependencies=_decision_dependencies(intent),
        )
        record_trace("context.update", state_changes=len(state_changes.preferences))
        record_trace(
            "invalidation.resolve",
            decisions_evaluated=0,
            decisions_invalidated=0,
            decisions_preserved=0,
        )
        proposal = {
            "schema": "itinerary-replan.v1",
            "proposal_id": str(uuid4()),
            "request_id": str(data.request_id),
            "trip_id": str(trip_id),
            "status": "proposed",
            "input_revision": view["trip"].get("revision"),
            "day": resolved_day,
            "options": [],
            "reason": "Build a sourced day draft first so I can replan without inventing places.",
            "state_changes": state_changes.model_dump(mode="json", by_alias=True),
            "weather_evidence": weather_evidence.model_dump(mode="json")
            if weather_evidence is not None
            else None,
            "decision_metadata": decision_metadata.model_dump(mode="json", by_alias=True),
            "unsupported_intents": state_changes.unsupported,
            "created_at": current.isoformat(),
            "expires_at": (current + timedelta(hours=2)).isoformat(),
        }
        conversation.metadata_json = {**conversation.metadata_json, "replan_proposal": proposal}
        return proposal
    day = resolved_day
    if day is None:
        raise ValueError("Which trip day should I change? Include a date or weekday.")
    affected, preserved = _affected_items(view, day, intent, current)
    state_changes, decision_metadata = _state_changes(view, day, intent, current, weather_evidence)
    record_trace("context.update", state_changes=len(state_changes.preferences))
    record_trace(
        "invalidation.resolve",
        decisions_evaluated=decision_metadata.decisions_evaluated,
        decisions_invalidated=decision_metadata.decisions_invalidated,
        decisions_preserved=decision_metadata.decisions_preserved,
    )
    destination = view["trip"].get("destination")
    options = [
        option
        for option in _candidate_options(draft.get("options") or [], intent)
        if in_destination_or_day_trip(option, destination, allow_day_trips=False)
    ]
    proposal_id = str(uuid4())
    built: list[dict[str, Any]] = []
    for variant in ("nearby", "lighter", "transit"):
        try:
            option = _build_option(
                options,
                view,
                preserved,
                affected,
                day,
                draft,
                intent,
                variant,
                proposal_id,
                current,
            )
        except (TypeError, ValueError):
            option = None
        if option and _option_signature(option["plans"]) not in {
            _option_signature(item["plans"]) for item in built
        }:
            option["id"] = f"option-{len(built) + 1}"
            built.append(option)
    target_affected = bool(
        intent.target_terms and any(item.get("kind") == "dining" for item in affected)
    )
    target_available = any(
        option.get("kind") == "dining" and _option_matches_terms(option, intent.target_terms)
        for option in options
    )
    target_planned = any(
        any(
            plan.get("kind") == "dining" and _option_matches_terms(plan, intent.target_terms)
            for plan in option.get("plans") or []
        )
        for option in built
    )
    if target_affected and not target_available:
        state_changes.unsatisfied = [
            *state_changes.unsatisfied,
            *[
                ReplanItemDecision(
                    item_id=str(item["id"]),
                    decision="affected",
                    reason="requested_target_not_sourced",
                    dependencies=["preference:target"],
                )
                for item in affected
                if item.get("kind") == "dining"
            ],
        ]
    elif target_affected and not target_planned:
        state_changes.unsatisfied = [
            *state_changes.unsatisfied,
            *[
                ReplanItemDecision(
                    item_id=str(item["id"]),
                    decision="affected",
                    reason="requested_target_does_not_fit",
                    dependencies=["preference:target", "constraint:opening_hours"],
                )
                for item in affected
                if item.get("kind") == "dining"
            ],
        ]
    if affected and not target_affected:
        built.append(
            {
                "id": f"option-{len(built) + 1}",
                "title": "Leave the rest open",
                "variant": "open",
                "summary": "Keep the protected plans and leave the affected time unscheduled.",
                "day": day,
                "plans": [],
                "changes": {
                    "removed": [item["title"] for item in affected],
                    "added": [],
                    "preserved": [item["title"] for item in preserved if item.get("starts_local")],
                },
                "warnings": [],
                "uncertainties": [],
                "source_urls": [],
            }
        )
    proposal = {
        "schema": "itinerary-replan.v1",
        "proposal_id": proposal_id,
        "request_id": str(data.request_id),
        "trip_id": str(trip_id),
        "status": "proposed",
        "input_revision": view["trip"].get("revision"),
        "day": day,
        "request": intent.model_dump(mode="json"),
        "affected_item_ids": [item["id"] for item in affected],
        "preserved_item_ids": [item["id"] for item in preserved],
        "state_changes": state_changes.model_dump(mode="json", by_alias=True),
        "weather_evidence": weather_evidence.model_dump(mode="json")
        if weather_evidence is not None
        else None,
        "decision_metadata": decision_metadata.model_dump(mode="json", by_alias=True),
        "unsupported_intents": state_changes.unsupported,
        "options": built[:3],
        "reason": None
        if built
        else "No sourced option fits the protected time and request. The itinerary is unchanged.",
        "created_at": current.isoformat(),
        "expires_at": (current + timedelta(hours=2)).isoformat(),
    }
    conversation.metadata_json = {**conversation.metadata_json, "replan_proposal": proposal}
    await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type="agent.plan_replan_proposed",
        entity_type="trip",
        entity_id=trip_id,
        details={
            "trip_id": str(trip_id),
            "proposal_id": proposal_id,
            "request_id": str(data.request_id),
            "day": day,
            "input_revision": view["trip"].get("revision"),
            "affected_item_ids": proposal["affected_item_ids"],
            "preserved_item_ids": proposal["preserved_item_ids"],
            "option_ids": [option["id"] for option in built],
            "state_changes": proposal["state_changes"],
            "decision_metadata": proposal["decision_metadata"],
            "provenance": (draft.get("provenance") or {}),
        },
    )
    return proposal


def _parse_iso(value: Any) -> datetime:
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError) as exc:
        raise PlanConflict("This replan proposal is invalid. Request fresh alternatives.") from exc


def _intervals_overlap(left_start, left_end, right_start, right_end):
    return left_start < right_end and right_start < left_end


def _validate_plans(
    plans: list[Mapping[str, Any]],
    current: list[TripItem],
    affected_ids: set[str],
    *,
    now: datetime,
    timezone: str | None = None,  # Kept for older callers; each plan carries its own timezone.
    day: str,
    weather: ReplanWeatherEvidence | Mapping[str, Any] | None = None,
):
    if weather is not None:
        target_date = (
            weather.target_date
            if isinstance(weather, ReplanWeatherEvidence)
            else weather.get("target_date")
        )
        if target_date is not None and str(target_date) != day:
            raise PlanConflict("Weather evidence targets a different itinerary day.")
    intervals = []
    for row in current:
        if (
            str(row.id) in affected_ids
            or (row.metadata_json or {}).get("plan_status") == "cancelled"
        ):
            continue
        if row.starts_at and row.ends_at:
            intervals.append((row.starts_at, row.ends_at, row.title))
    for plan in plans:
        validated = PlanInput.model_validate(plan)
        if _poor_weather(weather) and _weather_sensitive(
            plan.get("provenance") if isinstance(plan.get("provenance"), Mapping) else plan
        ):
            raise PlanConflict(
                "A selected replan option is marked unsuitable for the reported weather."
            )
        if validated.starts_local is None or validated.duration_minutes is None:
            raise PlanConflict("A selected replan option is not scheduled.")
        local_now = now.astimezone(ZoneInfo(validated.timezone)).replace(tzinfo=None)
        if validated.starts_local.date().isoformat() != day or validated.starts_local < local_now:
            raise PlanConflict("A selected replan option would schedule time in the past.")
        start = validated.starts_local.replace(tzinfo=ZoneInfo(validated.timezone)).astimezone(UTC)
        end = start + timedelta(minutes=validated.duration_minutes)
        if any(_intervals_overlap(start, end, left, right) for left, right, _ in intervals):
            raise PlanConflict("That option overlaps a protected itinerary item.")
        intervals.append((start, end, validated.title))


async def apply_replan(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    conversation: Conversation,
    data: ReplanAccept,
):
    """Atomically replace only future VAYCA-managed items under the proposal revision."""

    decision = await authorized_trip(repo, tenant_id, user_id, trip_id, required="edit")
    validate_operation_binding(
        data,
        trip_id=trip_id,
        user_id=user_id,
        access_id=decision["access_id"],
        access_mode=decision["mode"],
    )
    trip = decision["trip"]
    await repo.session.refresh(trip, with_for_update=True)
    rows = list(
        (
            await repo.session.execute(
                select(TripItem)
                .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
                .with_for_update()
            )
        ).scalars()
    )
    metadata = dict(conversation.metadata_json or {})
    proposal = metadata.get("replan_proposal")
    if not isinstance(proposal, Mapping) or proposal.get("proposal_id") != str(data.proposal_id):
        raise TenantScopeError("replan proposal is not in itinerary scope")
    if proposal.get("trip_id") != str(trip_id) or proposal.get("status") not in {
        "proposed",
        "accepted",
    }:
        raise PlanConflict("This replan proposal is no longer available.")
    if proposal.get("status") == "accepted":
        if (
            proposal.get("accepted_request_id") != str(data.request_id)
            or proposal.get("accepted_option_id") != data.option_id
        ):
            raise PlanConflict("This replan proposal was already used.")
        result = await agenda(repo, tenant_id, user_id, trip_id)
        result["change"] = proposal.get("change")
        if result["change"]:
            result["change"]["already_applied"] = True
        return result
    try:
        expires_at = _parse_iso(proposal["expires_at"])
    except KeyError as exc:
        raise PlanConflict("This replan proposal is invalid. Request fresh alternatives.") from exc
    if expires_at.tzinfo is None or expires_at <= datetime.now(UTC):
        raise PlanConflict("These alternatives expired. Ask for fresh options.")
    try:
        proposal_revision = _parse_iso(proposal["input_revision"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PlanConflict("This replan proposal is invalid. Request fresh alternatives.") from exc
    if data.expected_revision.tzinfo is None or not _same_instant(
        data.expected_revision, proposal_revision
    ):
        raise PlanConflict(
            "This proposal was built from an older itinerary. Refresh and try again."
        )
    current_revision = _revision(rows, trip)
    if data.expected_revision.tzinfo is None or not _same_instant(
        data.expected_revision, current_revision
    ):
        raise PlanConflict("This itinerary changed. Refresh it before accepting a replan.")
    proposal_options = proposal.get("options")
    if not isinstance(proposal_options, list):
        raise PlanConflict("This replan proposal is invalid. Request fresh alternatives.")
    option = next(
        (
            item
            for item in proposal_options
            if isinstance(item, Mapping) and item.get("id") == data.option_id
        ),
        None,
    )
    if option is None:
        raise ValueError("Choose one of the current replan options.")
    affected_values = proposal.get("affected_item_ids", [])
    preserved_values = proposal.get("preserved_item_ids", [])
    if not isinstance(affected_values, list) or not isinstance(preserved_values, list):
        raise PlanConflict("This replan proposal is invalid. Request fresh alternatives.")
    affected_ids = {str(item_id) for item_id in affected_values}
    current_by_id = {str(row.id): row for row in rows}
    affected = [current_by_id[item_id] for item_id in affected_ids if item_id in current_by_id]
    preserved_ids = {str(item_id) for item_id in preserved_values}
    if preserved_ids & affected_ids or not preserved_ids.issubset(current_by_id):
        raise PlanConflict("A preserved itinerary item changed. Request fresh alternatives.")
    acceptance_time = datetime.now(UTC)
    if len(affected) != len(affected_ids) or any(
        _is_fixed(row)
        or row.starts_at is None
        or row.starts_at.tzinfo is None
        or row.starts_at <= acceptance_time
        or (row.metadata_json or {}).get("plan_status") in {"completed", "in_progress"}
        for row in affected
    ):
        raise PlanConflict(
            "An affected item is no longer editable and future. Request fresh alternatives."
        )
    day = str(proposal.get("day") or "")
    plans = option.get("plans") if isinstance(option.get("plans"), list) else []
    weather_value = proposal.get("weather_evidence")
    weather = (
        ReplanWeatherEvidence.model_validate(
            {
                **weather_value,
                "authority": weather_value.get(
                    "authority",
                    "user_report"
                    if str(weather_value.get("source") or "").startswith("user")
                    else "provider",
                ),
            }
        )
        if isinstance(weather_value, Mapping)
        else None
    )
    if weather and weather.target_date and weather.target_date.isoformat() != day:
        raise PlanConflict("Weather evidence targets a different itinerary day.")
    _validate_plans(
        plans,
        rows,
        affected_ids,
        now=acceptance_time,
        day=day,
        weather=weather,
    )
    related_ids = affected_ids | {str(item_id) for item_id in preserved_values}
    snapshot_rows = [row for row in rows if str(row.id) in related_ids]
    if not snapshot_rows and plans and proposal.get("kind") != "recommendation_addition":
        raise PlanConflict("The saved itinerary changed. Request fresh alternatives.")
    snapshot_id = uuid4()
    snapshot = {
        "version": 1,
        "kind": proposal.get("kind") or "replan",
        "trip_id": str(trip_id),
        "day": day,
        "items": [_snapshot_row(row) for row in snapshot_rows],
    }
    now = datetime.now(UTC)
    for row in affected:
        row.metadata_json = {
            **(row.metadata_json or {}),
            "plan_status": "cancelled",
            "plan_replaced_by_replan": str(snapshot_id),
            "last_replan_request_id": str(data.request_id),
        }
        row.updated_at = now
    await repo.session.flush()
    created = []
    for index, plan in enumerate(plans):
        item_request_id = uuid5(
            NAMESPACE_URL,
            f"vayca:replan-item:{tenant_id}:{trip_id}:{data.proposal_id}:{data.option_id}:{index}",
        )
        created.append(
            await save_plan(
                repo,
                tenant_id,
                user_id,
                trip_id,
                PlanInput.model_validate(plan),
                request_id=item_request_id,
                source_message_id=data.request_id,
            )
        )
    await repo.session.flush()
    refreshed = list(
        (
            await repo.session.execute(
                select(TripItem)
                .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
                .with_for_update()
            )
        ).scalars()
    )
    after_revision = _revision(refreshed, trip)
    audit = await repo.create_audit_log(
        tenant_id,
        actor_user_id=user_id,
        event_type="agent.plan_replanned",
        entity_type="trip",
        entity_id=trip_id,
        audit_id=snapshot_id,
        details={
            "schema": "itinerary-replan-audit.v1",
            "trip_id": str(trip_id),
            "day": day,
            "proposal_id": str(data.proposal_id),
            "option_id": data.option_id,
            "operation": proposal.get("kind") or "replan",
            "request_id": str(data.request_id),
            "snapshot_id": str(snapshot_id),
            "snapshot_version": 1,
            "before_revision": current_revision.isoformat(),
            "after_revision": after_revision.isoformat(),
            "cancelled_item_ids": sorted(affected_ids),
            "created_item_ids": [item["id"] for item in created],
            "preserved_item_ids": sorted(set(preserved_values)),
            "state_changes": proposal.get("state_changes") or {},
            "decision_metadata": proposal.get("decision_metadata") or {},
            "undoable": True,
            "snapshot": snapshot,
            "provenance": {
                "schema": "itinerary-replan-provenance.v1",
                "request": proposal.get("request"),
                "option_id": data.option_id,
            },
        },
    )
    change = {
        "snapshot_id": str(audit.id),
        "snapshot_version": 1,
        "before_revision": current_revision.isoformat(),
        "after_revision": after_revision.isoformat(),
        "undoable": True,
        "already_applied": False,
        "state_changes": proposal.get("state_changes") or {},
    }
    metadata["replan_proposal"] = {
        **dict(proposal),
        "status": "accepted",
        "accepted_option_id": data.option_id,
        "accepted_request_id": str(data.request_id),
        "accepted_at": now.isoformat(),
        "change": change,
    }
    metadata["last_replan_change"] = {
        "trip_id": str(trip_id),
        "snapshot_id": str(audit.id),
        "revision": after_revision.isoformat(),
    }
    conversation.metadata_json = metadata
    result = await agenda(repo, tenant_id, user_id, trip_id)
    result["change"] = change
    result["replan"] = {
        "proposal_id": str(data.proposal_id),
        "option_id": data.option_id,
        "day": day,
        "preserved_item_ids": preserved_values,
        "cancelled_item_ids": sorted(affected_ids),
        "created_item_ids": [item["id"] for item in created],
    }
    return result


def replan_text(proposal: Mapping[str, Any]) -> str:
    day = proposal.get("day") or "that day"
    lines = [f"I can adjust {day} without changing your saved reservations."]
    preserved = proposal.get("preserved_item_ids") or []
    if preserved:
        lines.append(
            "Protected commitments stay fixed. Nothing changes until you choose an option."
        )
    for index, option in enumerate(proposal.get("options") or [], 1):
        lines.append(f"\n{index}. {option.get('title', 'Option')} — {option.get('summary', '')}")
        changes = option.get("changes") or {}
        if changes.get("removed"):
            lines.append("Changes: replace " + ", ".join(changes["removed"][:4]))
        if changes.get("added"):
            lines.append("Adds: " + ", ".join(changes["added"][:4]))
        for uncertainty in (option.get("uncertainties") or [])[:2]:
            lines.append("Note: " + uncertainty)
    if not proposal.get("options"):
        lines.append(str(proposal.get("reason") or "No feasible sourced option was found."))
    return "\n".join(lines)[:3200]


__all__ = [
    "ReplanAccept",
    "ReplanDecisionMetadata",
    "ReplanInput",
    "ReplanIntent",
    "ReplanItemDecision",
    "ReplanPreference",
    "ReplanStateChanges",
    "apply_replan",
    "create_replan_proposal",
    "fetch_replan_weather",
    "is_replan_request",
    "parse_replan_request",
    "replan_text",
]
