"""Deterministic itinerary impact analysis.

The service deliberately operates on small objects exposing the domain fields
(``TripItem`` and ``TripDependency`` contracts or their SQLAlchemy rows).  It
does not call a model or mutate canonical state.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any


class ImpactStatus(StrEnum):
    """The conservative result for one downstream itinerary item."""

    UNAFFECTED = "unaffected"
    HIGH_RISK = "high_risk"
    # ``AT_RISK`` keeps callers readable while preserving one wire value.
    AT_RISK = "high_risk"
    IMPOSSIBLE = "impossible"

    @property
    def label(self) -> str:
        return "high risk" if self is ImpactStatus.HIGH_RISK else self.value


@dataclass(frozen=True, slots=True)
class ItemImpact:
    """Impact and timing evidence for one itinerary item."""

    item_id: Any
    title: str
    kind: str
    status: ImpactStatus
    reason: str
    slack_minutes: int | None = None
    path_item_ids: tuple[Any, ...] = ()
    projected_start_at: datetime | None = None

    @property
    def high_risk(self) -> bool:
        return self.status is ImpactStatus.HIGH_RISK

    @property
    def affected(self) -> bool:
        return self.status is not ImpactStatus.UNAFFECTED

    @property
    def risk_level(self) -> str:
        return self.status.label


@dataclass(frozen=True, slots=True)
class ImpactAnalysis:
    """Complete, deterministic result for one changed item."""

    changed_item_id: Any
    impacts: tuple[ItemImpact, ...]
    projected_arrival_at: datetime | None = None

    @property
    def affected_item_ids(self) -> tuple[Any, ...]:
        return tuple(impact.item_id for impact in self.impacts if impact.affected)

    @property
    def impossible_item_ids(self) -> tuple[Any, ...]:
        return tuple(
            impact.item_id for impact in self.impacts if impact.status is ImpactStatus.IMPOSSIBLE
        )

    @property
    def high_risk_item_ids(self) -> tuple[Any, ...]:
        return tuple(
            impact.item_id for impact in self.impacts if impact.status is ImpactStatus.HIGH_RISK
        )

    @property
    def actionable(self) -> bool:
        return bool(self.affected_item_ids)

    @property
    def severity(self) -> str:
        if self.impossible_item_ids:
            return "high"
        if self.high_risk_item_ids:
            return "medium"
        return "none"

    def for_item(self, item_id: Any) -> ItemImpact | None:
        key = _key(_item_id(item_id) if _has_item_fields(item_id) else item_id)
        return next((impact for impact in self.impacts if _key(impact.item_id) == key), None)

    impact_for = for_item


class ImpactAnalysisService:
    """Traverse dependency edges and calculate reachable time slack.

    ``high_risk_threshold_minutes`` is intentionally explicit: a reachable
    reservation with less than that much slack needs review even when it is
    still technically reachable.  Rental pickup is treated as high-risk when
    late rather than impossible because many rental desks have a grace window;
    dining is impossible once its start is missed.
    """

    def __init__(self, *, high_risk_threshold_minutes: int = 60) -> None:
        if high_risk_threshold_minutes < 0:
            raise ValueError("high_risk_threshold_minutes must be non-negative")
        self.high_risk_threshold_minutes = high_risk_threshold_minutes

    def analyze(
        self,
        changed_item: Any,
        items: Iterable[Any] | Mapping[Any, Any] = (),
        dependencies: Iterable[Any] = (),
        delay_minutes: int | float | str | None = None,
        *,
        observed_arrival_at: datetime | None = None,
        changed_arrival_at: datetime | None = None,
    ) -> ImpactAnalysis:
        """Return all item impacts, including explicit unaffected items.

        ``changed_item`` may be an item object or its ID.  Inputs are accepted
        as mappings or sequences so the same deterministic algorithm works
        with repository rows and Pydantic domain contracts.
        """

        item_values = list(items.values()) if isinstance(items, Mapping) else list(items)
        if not item_values and _has_item_fields(changed_item):
            item_values = [changed_item]
        by_id = {_key(_item_id(item)): item for item in item_values}
        changed_id = _item_id(changed_item)
        changed = by_id.get(_key(changed_id), changed_item)
        if not _has_item_fields(changed):
            raise ValueError("changed_item must be an itinerary item or a known item ID")
        if _key(changed_id) not in by_id:
            by_id[_key(changed_id)] = changed

        scheduled_end = _item_end(changed)
        projected = _first_aware(changed_arrival_at, observed_arrival_at)
        if projected is None:
            projected = _metadata_datetime(changed, "actual_arrival_at", "observed_arrival_at")
        if projected is None:
            projected = _metadata_datetime(changed, "arrival_at")
        parsed_delay = _parse_delay(delay_minutes)
        if parsed_delay is None:
            parsed_delay = _metadata_delay(changed)
        if projected is None and scheduled_end is not None and parsed_delay is not None:
            projected = scheduled_end + timedelta(minutes=parsed_delay)
        if projected is None and scheduled_end is not None:
            # A zero-delay observation is useful for an unaffected result, but
            # no delay signal must not invent a disruption.
            projected = scheduled_end
        if (
            projected is not None
            and scheduled_end is not None
            and parsed_delay is not None
            and parsed_delay > 0
            and projected < scheduled_end
        ):
            projected = scheduled_end + timedelta(minutes=parsed_delay)
        if parsed_delay is None and projected is not None and scheduled_end is not None:
            parsed_delay = max(0, int((projected - scheduled_end).total_seconds() // 60))

        impacts: dict[str, ItemImpact] = {}
        item_order: list[str] = []
        for item in item_values:
            item_key = _key(_item_id(item))
            if item_key in impacts or item_key == _key(changed_id):
                continue
            item_order.append(item_key)
            impacts[item_key] = ItemImpact(
                item_id=_item_id(item),
                title=_item_title(item),
                kind=_item_kind(item),
                status=ImpactStatus.UNAFFECTED,
                reason="No reachable timing constraint was missed.",
                projected_start_at=_item_start(item),
            )

        adjacency: dict[str, list[Any]] = defaultdict(list)
        for dependency in dependencies:
            source = _value(dependency, "source_item_id")
            target = _value(dependency, "target_item_id")
            if source is None or target is None:
                continue
            if _key(source) not in by_id or _key(target) not in by_id:
                continue
            adjacency[_key(source)].append(dependency)
        for edges in adjacency.values():
            edges.sort(key=lambda edge: _key(_value(edge, "id")))

        if projected is not None and parsed_delay is not None and parsed_delay > 0:
            queue: deque[tuple[str, datetime, tuple[Any, ...]]] = deque(
                [(_key(changed_id), projected, (changed_id,))]
            )
            latest_arrival: dict[str, datetime] = {_key(changed_id): projected}
            while queue:
                source_key, source_arrival, path = queue.popleft()
                source_item = by_id[source_key]
                source_end = _item_end(source_item)
                propagated_end = max(
                    (value for value in (source_arrival, source_end) if value is not None),
                    default=source_arrival,
                )
                for edge in adjacency.get(source_key, ()):
                    target_id = _value(edge, "target_item_id")
                    if target_id is None:
                        continue
                    target_key = _key(target_id)
                    target = by_id.get(target_key)
                    if target is None:
                        continue
                    target_start = _item_start(target)
                    buffer = _parse_delay(_value(edge, "buffer_minutes")) or 0
                    slack = (
                        int((target_start - propagated_end).total_seconds() // 60) - buffer
                        if target_start is not None
                        else None
                    )
                    status, reason = self._classify(target, slack, buffer)
                    existing = impacts.get(target_key)
                    candidate = ItemImpact(
                        item_id=_item_id(target),
                        title=_item_title(target),
                        kind=_item_kind(target),
                        status=status,
                        reason=reason,
                        slack_minutes=slack,
                        path_item_ids=path + (_item_id(target),),
                        projected_start_at=target_start,
                    )
                    if existing is None or _is_more_severe(candidate.status, existing.status):
                        impacts[target_key] = candidate

                    target_end = _item_end(target)
                    next_arrival = max(
                        (
                            value
                            for value in (propagated_end + timedelta(minutes=buffer), target_end)
                            if value is not None
                        ),
                        default=propagated_end,
                    )
                    if next_arrival > latest_arrival.get(
                        target_key, datetime.min.replace(tzinfo=UTC)
                    ):
                        latest_arrival[target_key] = next_arrival
                        queue.append((target_key, next_arrival, path + (_item_id(target),)))

        return ImpactAnalysis(
            changed_item_id=changed_id,
            impacts=tuple(impacts[key] for key in item_order),
            projected_arrival_at=projected if parsed_delay and parsed_delay > 0 else None,
        )

    def _classify(
        self,
        target: Any,
        slack_minutes: int | None,
        buffer_minutes: int,
    ) -> tuple[ImpactStatus, str]:
        if slack_minutes is None:
            return ImpactStatus.UNAFFECTED, "The reservation has no timed reachability constraint."
        kind = _item_kind(target)
        if slack_minutes < 0:
            if kind == "rental_car":
                return (
                    ImpactStatus.HIGH_RISK,
                    "Arrival misses rental pickup by "
                    f"{-slack_minutes} minutes; grace period is unconfirmed.",
                )
            return (
                ImpactStatus.IMPOSSIBLE,
                f"Arrival misses the {kind.replace('_', ' ')} start by {-slack_minutes} minutes.",
            )
        if slack_minutes < self.high_risk_threshold_minutes:
            return (
                ImpactStatus.HIGH_RISK,
                f"Only {slack_minutes} minutes remain after the {buffer_minutes}-minute buffer.",
            )
        return ImpactStatus.UNAFFECTED, "The item remains reachable after its required buffer."


def _value(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _item_id(item: Any) -> Any:
    return _value(item, "id", item)


def _item_title(item: Any) -> str:
    return str(_value(item, "title", _value(item, "name", "Itinerary item")))


def _item_kind(item: Any) -> str:
    value = _value(item, "kind", "other")
    return str(getattr(value, "value", value)).lower()


def _item_start(item: Any) -> datetime | None:
    return _aware(_value(item, "starts_at"))


def _item_end(item: Any) -> datetime | None:
    return _aware(_value(item, "ends_at")) or _item_start(item)


def _metadata(item: Any) -> Mapping[str, Any]:
    value = _value(item, "metadata", _value(item, "metadata_json", {}))
    return value if isinstance(value, Mapping) else {}


def _metadata_datetime(item: Any, *keys: str) -> datetime | None:
    metadata = _metadata(item)
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, datetime):
            return _aware(value)
        if isinstance(value, str):
            try:
                return _aware(datetime.fromisoformat(value.replace("Z", "+00:00")))
            except ValueError:
                continue
    return None


def _metadata_delay(item: Any) -> int | None:
    for key in ("delay_minutes", "arrival_delay_minutes", "delay"):
        value = _parse_delay(_metadata(item).get(key))
        if value is not None:
            return value
    return None


def _parse_delay(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = int(float(value))
    except (TypeError, ValueError):
        return None
    return result if result >= 0 else None


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(UTC)


def _first_aware(*values: datetime | None) -> datetime | None:
    for value in values:
        aware = _aware(value)
        if aware is not None:
            return aware
    return None


def _key(value: Any) -> str:
    return str(value)


def _has_item_fields(value: Any) -> bool:
    return _value(value, "id", None) is not None and _value(value, "kind", None) is not None


def _is_more_severe(left: ImpactStatus, right: ImpactStatus) -> bool:
    order = {
        ImpactStatus.UNAFFECTED: 0,
        ImpactStatus.HIGH_RISK: 1,
        ImpactStatus.IMPOSSIBLE: 2,
    }
    return order[left] > order[right]


ImpactResult = ImpactAnalysis
Impact = ItemImpact


__all__ = [
    "Impact",
    "ImpactAnalysis",
    "ImpactAnalysisService",
    "ImpactResult",
    "ImpactStatus",
    "ItemImpact",
]
