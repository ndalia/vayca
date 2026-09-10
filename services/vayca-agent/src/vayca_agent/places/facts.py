"""Deterministic place facts, freshness, and contradiction handling.

Facts are observations, rather than mutable provider snapshots.  The resolver
keeps every observation for provenance and exposes one effective value only
when it is current and above the configured confidence floor.  Unknown values
stay unknown; in particular, an unknown price is never treated as free.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import Field, field_validator

from vayca_agent.domain.base import DomainModel

FACT_ALIASES = {
    "hours": "opening_hours",
    "opening_hours": "opening_hours",
    "regular_hours": "opening_hours",
    "regular_opening_hours": "opening_hours",
    "price": "price_level",
    "price_level": "price_level",
    "cost": "cost_estimate",
    "cost_estimate": "cost_estimate",
    "diet": "dietary",
    "dietary": "dietary",
    "rating": "rating",
    "review_count": "review_count",
    "business_status": "business_status",
}


class FactPolicy(DomainModel):
    """Retention and confidence policy for one normalized fact type."""

    fact_type: str = Field(min_length=1, max_length=80)
    ttl_seconds: int | None = Field(default=None, ge=0)
    min_confidence: float = Field(default=0.5, ge=0, le=1)
    retain_value: bool = False


class FactObservation(DomainModel):
    """One provider or user observation with immutable provenance."""

    place_id: str = Field(min_length=1, max_length=200)
    fact_type: str = Field(min_length=1, max_length=80)
    value: Any = None
    source: str = Field(min_length=1, max_length=120)
    observed_at: datetime
    expires_at: datetime | None = None
    confidence: float = Field(default=0.5, ge=0, le=1)
    reliability: float = Field(default=1.0, ge=0, le=1)
    retain_value: bool = False
    provenance: dict[str, Any] = Field(default_factory=dict)

    @field_validator("observed_at", "expires_at")
    @classmethod
    def utc_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("fact timestamps must include a timezone")
        return value.astimezone(UTC)

    @field_validator("fact_type")
    @classmethod
    def normalize_type(cls, value: str) -> str:
        return canonical_fact_type(value)


class ResolvedFact(DomainModel):
    """Effective fact plus its freshness and selected evidence."""

    fact_type: str = Field(min_length=1, max_length=80)
    value: Any = None
    source: str = Field(min_length=1, max_length=120)
    observed_at: datetime
    expires_at: datetime | None = None
    confidence: float = Field(ge=0, le=1)
    known: bool = False
    stale: bool = False
    provenance: dict[str, Any] = Field(default_factory=dict)


class FactSet(DomainModel):
    """All evidence for a place and the effective value for each fact type."""

    place_id: str = Field(min_length=1, max_length=200)
    facts: dict[str, ResolvedFact] = Field(default_factory=dict)
    evidence: dict[str, list[FactObservation]] = Field(default_factory=dict)
    contradictions: dict[str, list[FactObservation]] = Field(default_factory=dict)
    resolved_at: datetime

    @field_validator("resolved_at")
    @classmethod
    def utc_resolved_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("resolved_at must include a timezone")
        return value.astimezone(UTC)

    def get(self, fact_type: str) -> ResolvedFact | None:
        return self.facts.get(canonical_fact_type(fact_type))


DEFAULT_FACT_POLICIES: dict[str, FactPolicy] = {
    "opening_hours": FactPolicy(
        fact_type="opening_hours", ttl_seconds=86_400, min_confidence=0.6, retain_value=False
    ),
    "price_level": FactPolicy(
        fact_type="price_level", ttl_seconds=7 * 86_400, min_confidence=0.5, retain_value=False
    ),
    "cost_estimate": FactPolicy(
        fact_type="cost_estimate", ttl_seconds=86_400, min_confidence=0.6, retain_value=False
    ),
    "dietary": FactPolicy(
        fact_type="dietary", ttl_seconds=30 * 86_400, min_confidence=0.7, retain_value=False
    ),
    "rating": FactPolicy(
        fact_type="rating", ttl_seconds=7 * 86_400, min_confidence=0.5, retain_value=False
    ),
    "review_count": FactPolicy(
        fact_type="review_count", ttl_seconds=7 * 86_400, min_confidence=0.5, retain_value=False
    ),
    "business_status": FactPolicy(
        fact_type="business_status", ttl_seconds=86_400, min_confidence=0.8, retain_value=False
    ),
}


def canonical_fact_type(value: str) -> str:
    """Normalize a fact name without interpreting its value."""

    normalized = "_".join(value.strip().casefold().replace("-", " ").split())
    return FACT_ALIASES.get(normalized, normalized)


def resolve_facts(
    observations: list[FactObservation] | tuple[FactObservation, ...] | list[Any] | tuple[Any, ...],
    *,
    place_id: str | None = None,
    now: datetime | None = None,
    policies: Mapping[str, FactPolicy] | None = None,
) -> FactSet:
    """Resolve current facts while retaining stale and conflicting evidence.

    A stale observation is included in ``facts`` with ``known=False`` so a
    caller can explain why enrichment was requested.  Conflicting fresh values
    are never silently discarded: every conflicting observation is available in
    ``contradictions`` and the selected value is chosen by effective confidence,
    recency, and stable source name.
    """

    now = _utc(now or datetime.now(UTC))
    if not observations and place_id is None:
        raise ValueError("place_id is required when no observations are supplied")
    normalized: list[FactObservation] = []
    for raw_observation in observations:
        observation = _coerce_observation(raw_observation)
        if place_id is not None and str(observation.place_id) != str(place_id):
            continue
        if observation.fact_type != canonical_fact_type(observation.fact_type):
            observation = observation.model_copy(
                update={"fact_type": canonical_fact_type(observation.fact_type)}
            )
        normalized.append(observation)
    if place_id is None:
        place_id = normalized[0].place_id if normalized else "unknown"
    policy_map = {
        canonical_fact_type(key): value
        for key, value in (policies or DEFAULT_FACT_POLICIES).items()
    }
    grouped: dict[str, list[FactObservation]] = {}
    for observation in normalized:
        grouped.setdefault(observation.fact_type, []).append(observation)

    facts: dict[str, ResolvedFact] = {}
    contradictions: dict[str, list[FactObservation]] = {}
    for fact_type, values in grouped.items():
        policy = policy_map.get(fact_type, FactPolicy(fact_type=fact_type))
        ordered = sorted(
            values,
            key=lambda item: (
                not _is_stale(item, policy, now),
                item.value is not None,
                _effective_confidence(item),
                item.observed_at,
                item.source,
            ),
            reverse=True,
        )
        selected = ordered[0]
        stale = _is_stale(selected, policy, now)
        confidence = _effective_confidence(selected)
        known = not stale and selected.value is not None and confidence >= policy.min_confidence
        facts[fact_type] = ResolvedFact(
            fact_type=fact_type,
            value=selected.value,
            source=selected.source,
            observed_at=selected.observed_at,
            expires_at=_expiry(selected, policy),
            confidence=confidence,
            known=known,
            stale=stale,
            provenance=dict(selected.provenance),
        )
        fresh = [item for item in values if not _is_stale(item, policy, now)]
        distinct = {_stable_value(item.value) for item in fresh if item.value is not None}
        if len(distinct) > 1:
            contradictions[fact_type] = fresh

    return FactSet(
        place_id=str(place_id),
        facts=facts,
        evidence=grouped,
        contradictions=contradictions,
        resolved_at=now,
    )


def observation_from_mapping(
    place_id: str,
    source: str,
    fact_type: str,
    value: Any,
    *,
    observed_at: datetime | None = None,
    expires_at: datetime | None = None,
    confidence: float = 0.5,
    reliability: float = 1.0,
    retain_value: bool = False,
    provenance: Mapping[str, Any] | None = None,
) -> FactObservation:
    """Build a normalized observation from a provider adapter payload."""

    normalized_type = canonical_fact_type(fact_type)
    if normalized_type == "opening_hours" and value is not None:
        # Keep one authoritative hours parser in ``constraints``.  Import
        # lazily so fact resolution remains usable in corpus-only workers.
        from .constraints import normalize_hours

        value = normalize_hours(value, source=source, confidence=confidence)

    return FactObservation(
        place_id=str(place_id),
        source=source,
        fact_type=normalized_type,
        value=value,
        observed_at=observed_at or datetime.now(UTC),
        expires_at=expires_at,
        confidence=confidence,
        reliability=reliability,
        retain_value=retain_value,
        provenance=dict(provenance or {}),
    )


def _coerce_observation(value: FactObservation | Mapping[str, Any] | Any) -> FactObservation:
    """Accept a stored ``PlaceFactRecord`` or a wire mapping at the boundary."""

    if isinstance(value, FactObservation):
        return value
    if isinstance(value, Mapping):
        payload = {
            key: value[key]
            for key in (
                "place_id",
                "fact_type",
                "value",
                "value_json",
                "source",
                "observed_at",
                "expires_at",
                "freshness_expires_at",
                "confidence",
                "reliability",
                "retain_value",
                "provenance",
                "provenance_json",
                "provider_policy",
                "provider_policy_json",
            )
            if key in value
        }
    else:
        payload = {
            "place_id": getattr(value, "place_id", None),
            "fact_type": getattr(value, "fact_type", None),
            "value": getattr(value, "value", getattr(value, "value_json", None)),
            "source": getattr(value, "source", "unknown"),
            "observed_at": getattr(value, "observed_at", None),
            "expires_at": getattr(
                value, "expires_at", getattr(value, "freshness_expires_at", None)
            ),
            "confidence": getattr(value, "confidence", 0.5),
            "reliability": getattr(value, "reliability", 1.0),
            "provenance": getattr(value, "provenance", getattr(value, "provenance_json", {})),
        }
        provider_policy = getattr(value, "provider_policy_json", {}) or {}
        payload["retain_value"] = bool(provider_policy.get("retain_raw_value", False))
    if ("value" not in payload or payload.get("value") is None) and "value_json" in payload:
        payload["value"] = payload.pop("value_json")
    if (
        "expires_at" not in payload or payload.get("expires_at") is None
    ) and "freshness_expires_at" in payload:
        payload["expires_at"] = payload.pop("freshness_expires_at")
    if "provenance" not in payload and "provenance_json" in payload:
        payload["provenance"] = payload.pop("provenance_json")
    provider_policy = payload.get("provider_policy") or payload.get("provider_policy_json") or {}
    if "retain_value" not in payload and isinstance(provider_policy, Mapping):
        payload["retain_value"] = bool(provider_policy.get("retain_raw_value", False))
    payload.pop("provider_policy", None)
    payload.pop("provider_policy_json", None)
    return FactObservation.model_validate(payload)


def can_visit(
    hours: Mapping[str, Any] | Any | None,
    arrival_at: datetime,
    duration_minutes: int,
) -> bool | None:
    """Return whether a visit fits the canonical constraints hours model.

    ``places.constraints`` owns hour normalization and overnight/closure
    semantics.  This compatibility wrapper keeps the facts API tri-state while
    avoiding a second hours implementation that could drift from the planner.
    """

    from .constraints import can_visit as check_visit

    place_id = "fact-place"
    result = check_visit(place_id, hours, arrival_at, max(1, duration_minutes))
    if result.status in {"UNKNOWN_HOURS", "STALE_HOURS", "LOW_CONFIDENCE_HOURS"}:
        return None
    return result.allowed


def fact_can_visit(facts: FactSet, arrival_at: datetime, duration_minutes: int) -> bool | None:
    """Apply :func:`can_visit` only to a current, sufficiently trusted fact."""

    fact = facts.get("opening_hours")
    if fact is None or not fact.known:
        return None
    return can_visit(fact.value, arrival_at, duration_minutes)


def _effective_confidence(observation: FactObservation) -> float:
    return max(0.0, min(1.0, observation.confidence * observation.reliability))


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must include a timezone")
    return value.astimezone(UTC)


def _expiry(observation: FactObservation, policy: FactPolicy) -> datetime | None:
    if observation.expires_at is not None:
        return observation.expires_at
    if policy.ttl_seconds is None:
        return None
    return observation.observed_at + timedelta(seconds=policy.ttl_seconds)


def _is_stale(observation: FactObservation, policy: FactPolicy, now: datetime) -> bool:
    expiry = _expiry(observation, policy)
    return expiry is not None and now >= expiry


def _stable_value(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        return repr(value)


__all__ = [
    "DEFAULT_FACT_POLICIES",
    "FACT_ALIASES",
    "FactObservation",
    "FactPolicy",
    "FactSet",
    "ResolvedFact",
    "can_visit",
    "canonical_fact_type",
    "fact_can_visit",
    "observation_from_mapping",
    "resolve_facts",
]
