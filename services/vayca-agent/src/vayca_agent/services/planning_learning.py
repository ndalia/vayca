"""Small, decayed passive travel-style signals from existing place events."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

SIGNAL_VALUES = {
    "walking_style": {"clustered", "mixed", "spread"},
    "neighborhood_strategy": {"one_area", "few_areas", "whole_city"},
}
NEGATIVE_EVENTS = {
    "rejected",
    "recommendation_rejected",
    "recommendation_ignored",
    "itinerary_removed",
    "replanned_away",
    "disliked",
}


def _value(event: Any, key: str):
    payload = (
        event.get("payload", {}) if isinstance(event, Mapping) else getattr(event, "payload", {})
    )
    if not isinstance(payload, Mapping):
        return None, None
    context = payload.get("context", payload.get("planning", {}))
    if not isinstance(context, Mapping):
        return None, None
    value = context.get(key)
    if value not in SIGNAL_VALUES[key]:
        return None
    return value


def derive_passive_planning_signals(
    events: Iterable[Any], *, now: datetime | None = None
) -> dict[str, dict[str, object]]:
    """Return repeated, low-weight signals; explicit preferences stay authoritative."""

    current = now or datetime.now(UTC)
    scores: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for event in events:
        created = getattr(event, "created_at", None)
        if not isinstance(created, datetime):
            created = current
        elif created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        age_days = max(0.0, (current - created.astimezone(UTC)).total_seconds() / 86400)
        decay = math.exp(-age_days / 90)
        payload = (
            event.get("payload", {})
            if isinstance(event, Mapping)
            else getattr(event, "payload", {})
        )
        kind = (
            str(payload.get("event_type") or "").casefold() if isinstance(payload, Mapping) else ""
        )
        sign = -1 if kind in NEGATIVE_EVENTS else 1
        for key in SIGNAL_VALUES:
            value = _value(event, key)
            if value is None:
                continue
            scores[key][value] += sign * decay
            counts[key][value] += 1
    result: dict[str, dict[str, object]] = {}
    for key, values in scores.items():
        if not values:
            continue
        value, score = max(values.items(), key=lambda item: (item[1], item[0]))
        count = counts[key][value]
        if count < 2 or score <= 0:
            continue
        result[key] = {
            "value": value,
            "weight": round(min(0.25, 0.05 + count * 0.03), 3),
            "evidence_count": count,
        }
    return result


__all__ = ["derive_passive_planning_signals"]
