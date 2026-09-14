"""Deterministic, revision-bound replans for the canonical itinerary."""

from __future__ import annotations

import re
from collections.abc import Mapping
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from vayca_agent.db.models import Conversation, TripItem
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.recommendation.geography import in_destination_or_day_trip
from vayca_agent.recommendation.models import SightseeingPreferences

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
)
from .sightseeing import build_day_draft, trip_days


class ReplanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=3, max_length=500)
    day: date | None = None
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
    preserve_terms: list[str] = Field(default_factory=list, max_length=6)
    day_hint: str | None = None
    window_start: int | None = Field(default=None, ge=0, le=1440)
    window_end: int | None = Field(default=None, ge=0, le=1440)
    unexpected_spend: str | None = None


def _clean_term(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip(" .,!?;:"))


def is_replan_request(text: str) -> bool:
    """Recognize only actionable state changes, not generic recommendation asks."""

    lowered = text.casefold().replace("’", "'")
    return bool(
        re.search(
            r"\b(?:replan|re-plan|less walking|avoid walking|make .{0,25}easier|"
            r"i(?:'m| am) tired|running late|running early|cheaper|lower spend|"
            r"unexpected spend|keep\s+(?:the\s+)?(?:dinner|lunch|breakfast|hotel|flight)|"
            r"keep .{0,50}(?:fixed|unchanged|as is|exactly\s+as\s+it\s+is))\b",
            lowered,
        )
    )


def parse_replan_request(text: str) -> ReplanIntent | None:
    """Parse bounded request-scoped constraints without changing saved preferences."""

    if not is_replan_request(text):
        return None
    lowered = text.casefold().replace("’", "'")
    preserve_terms = []
    for match in re.finditer(
        r"\bkeep\s+(?:the\s+)?(?P<term>dinner|lunch|breakfast|hotel|flight|[^,.!?;]{1,40})",
        lowered,
    ):
        term = _clean_term(match.group("term"))
        term = re.sub(r"\s+(?:fixed|unchanged|as is)$", "", term)
        if term and term not in preserve_terms:
            preserve_terms.append(term)
    hint = None
    iso = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", lowered)
    if iso:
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
    elif re.search(r"\b(?:this\s+)?evening\b", lowered):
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
    return ReplanIntent(
        raw=text,
        tired=bool(re.search(r"\b(?:tired|exhausted|hot)\b", lowered)),
        less_walking=bool(re.search(r"\b(?:less walking|avoid walking|easier)\b", lowered)),
        cheaper=bool(re.search(r"\b(?:cheaper|lower spend|budget)\b", lowered)),
        running_late=bool(re.search(r"\brunning\s+(?:late|early)\b", lowered)),
        preserve_terms=preserve_terms,
        day_hint=hint,
        window_start=window_start,
        window_end=window_end,
        unexpected_spend=unexpected_spend,
    )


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
    timezone = view["trip"]["timezone"]
    local_now = now.astimezone(ZoneInfo(timezone)).replace(tzinfo=None)
    affected, preserved = [], []
    for item in view["items"]:
        if _local_day(item, timezone) != day or item.get("status") == "cancelled":
            continue
        fixed = (
            not item.get("editable")
            or item.get("status") == "booked"
            or item.get("kind") == "flight"
        )
        start = datetime.fromisoformat(item["starts_local"]) if item.get("starts_local") else None
        past = bool(start and start < local_now)
        protected = fixed or past or _title_matches(item, intent.preserve_terms)
        minute = _local_minute(item, timezone)
        in_window = (
            intent.window_start is None
            or minute is None
            or intent.window_start <= minute < (intent.window_end or 1440)
        )
        if protected or not in_window:
            preserved.append(item)
        elif item.get("editable") and item.get("status") not in {"booked", "cancelled"}:
            affected.append(item)
        else:
            preserved.append(item)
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
) -> dict[str, Any]:
    bounded = list(preserved)
    timezone = view["trip"]["timezone"]
    local_now = now.astimezone(ZoneInfo(timezone))
    start = intent.window_start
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
                "ends_local": _clock(day, start),
            }
        )
    if intent.window_end is not None and intent.window_end < 1440:
        bounded.append(
            {
                "id": "replan-window-after",
                "title": "Replan window end",
                "kind": "transit",
                "status": "booked",
                "editable": False,
                "starts_local": _clock(day, intent.window_end),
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
    if stop.get("travel_source") == "unknown_transfer":
        note = (note + " Travel time is an estimate until you confirm the route.").strip()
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
            "source": "frozen_itinerary_draft",
            "draft_id": draft.get("draft_id") or draft.get("id"),
            "draft_version": draft.get("version"),
            "proposal_id": proposal_id,
            "source_url": source_url,
            "source_title": option.get("source_title"),
            "verification_level": option.get("verification_level", "unknown"),
            "hours_status": stop.get("hours_status", "unknown"),
            "travel_source": stop.get("travel_source", "unknown_transfer"),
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
    preferences = _preferences(draft["itinerary"]["preferences"], intent, variant)
    itinerary = build_day_draft(options, _day_view(view, day, preserved, intent, now), preferences)
    record = next((item for item in itinerary["days"] if item["date"] == day), None)
    if record is None:
        return None
    timezone = view["trip"]["timezone"]
    local_now = now.astimezone(ZoneInfo(timezone)).replace(tzinfo=None)
    plans = []
    for stop in record.get("schedule") or []:
        index = stop.get("option_index")
        if type(index) is not int or not 0 <= index < len(options):
            continue
        if datetime.fromisoformat(str(stop["starts_local"])) < local_now:
            continue
        plans.append(
            _plan_for_stop(
                options[index],
                stop,
                day=day,
                draft=draft,
                timezone=timezone,
                proposal_id=proposal_id,
            )
        )
    if not plans and not affected:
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
    if any(plan["provenance"].get("travel_source") == "unknown_transfer" for plan in plans):
        unknowns.append("Travel time is estimated until the route is checked.")
    if intent.cheaper and not all(
        isinstance(options[index].get("price_level"), int) and options[index]["price_level"] <= 2
        for index in record.get("option_indices") or []
        if type(index) is int and 0 <= index < len(options)
    ):
        unknowns.append("Lower spend is unverified where the source has no price level.")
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
) -> dict[str, Any]:
    """Build and persist a short-lived proposal; this function never mutates TripItems."""

    intent = parse_replan_request(data.text)
    if intent is None:
        raise ValueError("Tell me what changed, such as ‘I’m tired—make this afternoon easier’.")
    current = now or datetime.now(UTC)
    existing = (conversation.metadata_json or {}).get("replan_proposal")
    if (
        isinstance(existing, Mapping)
        and existing.get("request_id") == str(data.request_id)
        and existing.get("input_revision") == view["trip"].get("revision")
        and existing.get("status") == "proposed"
    ):
        return deepcopy(dict(existing))
    draft = await get_or_freeze_draft(
        repo,
        conversation,
        tenant_id=tenant_id,
        actor_user_id=user_id,
        trip_id=trip_id,
        fallback=(conversation.metadata_json or {}).get("recommendation_options"),
    )
    if not draft or not isinstance(draft.get("itinerary"), Mapping):
        proposal = {
            "schema": "itinerary-replan.v1",
            "proposal_id": str(uuid4()),
            "request_id": str(data.request_id),
            "trip_id": str(trip_id),
            "status": "proposed",
            "input_revision": view["trip"].get("revision"),
            "day": data.day.isoformat() if data.day else None,
            "options": [],
            "reason": "Build a sourced day draft first so I can replan without inventing places.",
            "created_at": current.isoformat(),
            "expires_at": (current + timedelta(hours=2)).isoformat(),
        }
        conversation.metadata_json = {**conversation.metadata_json, "replan_proposal": proposal}
        return proposal
    day = _resolve_day(view, intent, current, data.day)
    if day is None:
        raise ValueError("Which trip day should I change? Include a date or weekday.")
    affected, preserved = _affected_items(view, day, intent, current)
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
    if affected:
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
            "option_ids": [option["id"] for option in built],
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
    timezone: str,
    day: str,
):
    intervals = []
    local_now = now.astimezone(ZoneInfo(timezone)).replace(tzinfo=None)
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
        if validated.starts_local is None or validated.duration_minutes is None:
            raise PlanConflict("A selected replan option is not scheduled.")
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
    if len(affected) != len(affected_ids) or any(_is_fixed(row) for row in affected):
        raise PlanConflict("A protected itinerary item changed. Request fresh alternatives.")
    day = str(proposal.get("day") or "")
    plans = option.get("plans") if isinstance(option.get("plans"), list) else []
    _validate_plans(
        plans, rows, affected_ids, now=datetime.now(UTC), timezone=trip.timezone, day=day
    )
    related_ids = affected_ids | {str(item_id) for item_id in preserved_values}
    snapshot_rows = [row for row in rows if str(row.id) in related_ids]
    if not snapshot_rows and plans:
        raise PlanConflict("The saved itinerary changed. Request fresh alternatives.")
    snapshot_id = uuid4()
    snapshot = {
        "version": 1,
        "kind": "replan",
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
            "request_id": str(data.request_id),
            "snapshot_id": str(snapshot_id),
            "snapshot_version": 1,
            "before_revision": current_revision.isoformat(),
            "after_revision": after_revision.isoformat(),
            "cancelled_item_ids": sorted(affected_ids),
            "created_item_ids": [item["id"] for item in created],
            "preserved_item_ids": sorted(set(preserved_values)),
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
    "ReplanInput",
    "ReplanIntent",
    "apply_replan",
    "create_replan_proposal",
    "is_replan_request",
    "parse_replan_request",
    "replan_text",
]
