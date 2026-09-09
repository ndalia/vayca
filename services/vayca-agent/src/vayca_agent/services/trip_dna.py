"""Small, internal trip-style projection built from canonical trip records."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import select

from vayca_agent.db.models import Preference

from .plans import owned_trip

TripPace = Literal["relaxed", "balanced", "full", "unknown"]
DNA_VERSION = "v1"
_STYLE_KEY_TERMS = (
    "activity",
    "budget",
    "cuisine",
    "diet",
    "food",
    "hotel",
    "outdoor",
    "pace",
    "restaurant",
    "shopping",
    "vibe",
)


@dataclass(frozen=True, slots=True)
class TripDNA:
    """Non-sensitive style signals; source rows remain the system of record."""

    version: str
    source_trip_id: UUID
    destination: str | None
    duration_days: int
    pace: TripPace
    item_counts: tuple[tuple[str, int], ...]
    explicit_preferences: tuple[str, ...]
    evidence_item_ids: tuple[UUID, ...]
    preference_keys: tuple[str, ...]

    @property
    def item_count(self) -> int:
        return sum(count for _, count in self.item_counts)

    def context(self) -> str:
        """Return a bounded prompt hint without exposing source identifiers."""

        parts = []
        if self.pace != "unknown":
            parts.append(f"{self.pace} pace")
        mix = ", ".join(
            f"{count} {kind.replace('_', ' ')}"
            for kind, count in self.item_counts
            if kind not in {"flight", "hotel"}
        )
        if mix:
            parts.append(f"activity mix: {mix}")
        if self.explicit_preferences:
            parts.append("explicit preferences: " + "; ".join(self.explicit_preferences))
        if not parts:
            return "No trip-style signal is available yet."
        return (
            "Internal trip-style inspiration: "
            + "; ".join(parts)
            + ". Use this only as a style signal; current trip dates, bookings, and travelers "
            "remain authoritative, and never copy reservations."
        )

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _kind_value(item: Any) -> str:
    kind = getattr(item, "kind", "other")
    return str(getattr(kind, "value", kind))


def _active(item: Any) -> bool:
    metadata = getattr(item, "metadata_json", None) or {}
    return metadata.get("plan_status") != "cancelled"


def _preference_text(row: Any) -> str | None:
    if getattr(row, "source", None) != "user_explicit":
        return None
    key = str(getattr(row, "preference_key", "")).casefold()
    if not key.startswith("note_") and not any(term in key for term in _STYLE_KEY_TERMS):
        return None
    value = getattr(row, "value", None)
    text = value.get("text") if isinstance(value, dict) else None
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    return text[:180] or None


def build_trip_dna(trip: Any, items: Sequence[Any], preferences: Sequence[Any] = ()) -> TripDNA:
    """Build deterministic style signals from one already-authorized trip."""

    active_items = [item for item in items if _active(item)]
    counts = Counter(_kind_value(item) for item in active_items)
    ordered_counts = tuple(sorted(counts.items()))
    item_ids = tuple(item.id for item in active_items if isinstance(item.id, UUID))
    preference_values: list[str] = []
    preference_keys: list[str] = []
    seen_preferences: set[str] = set()
    for row in preferences:
        text = _preference_text(row)
        if not text or text.casefold() in seen_preferences:
            continue
        seen_preferences.add(text.casefold())
        preference_values.append(text)
        preference_keys.append(str(row.preference_key))
        if len(preference_values) == 8:
            break

    starts_on = getattr(trip, "starts_on", None)
    ends_on = getattr(trip, "ends_on", None)
    duration_days = (
        max(1, (ends_on - starts_on).days + 1)
        if isinstance(starts_on, date) and isinstance(ends_on, date)
        else 1
    )
    activity_count = sum(count for kind, count in ordered_counts if kind not in {"flight", "hotel"})
    rate = activity_count / duration_days
    pace: TripPace = (
        "unknown"
        if activity_count == 0
        else "relaxed"
        if rate <= 1
        else "balanced"
        if rate <= 2.5
        else "full"
    )
    return TripDNA(
        version=DNA_VERSION,
        source_trip_id=trip.id,
        destination=getattr(trip, "destination", None),
        duration_days=duration_days,
        pace=pace,
        item_counts=ordered_counts,
        explicit_preferences=tuple(preference_values),
        evidence_item_ids=item_ids,
        preference_keys=tuple(preference_keys),
    )


async def load_owned_trip_dna(repo: Any, tenant_id: UUID, user_id: UUID, trip_id: UUID) -> TripDNA:
    """Load the projection only after enforcing the normal owner check."""

    trip = await owned_trip(repo, tenant_id, user_id, trip_id)
    items = await repo.list_trip_items(tenant_id, trip_id)
    preferences = (
        (
            await repo.session.execute(
                select(Preference)
                .where(
                    Preference.tenant_id == tenant_id,
                    Preference.user_id == user_id,
                    Preference.source == "user_explicit",
                )
                .order_by(Preference.preference_key)
                .limit(20)
            )
        )
        .scalars()
        .all()
    )
    return build_trip_dna(trip, items, preferences)
