"""Provider-independent place identity matching with explainable scores."""

from __future__ import annotations

import re
from urllib.parse import urlparse

from pydantic import Field

from vayca_agent.domain.base import DomainModel

from .models import Place


class PlaceMatchScore(DomainModel):
    candidate_id: str
    score: float = Field(ge=0, le=1)
    matched_signals: list[str] = Field(default_factory=list, max_length=20)
    ambiguous: bool = False


class PlaceMatchCandidate(DomainModel):
    place: Place
    match: PlaceMatchScore


class PlaceResolver:
    """Resolve candidates conservatively; callers decide whether to merge."""

    def score(self, incoming: Place, candidate: Place) -> PlaceMatchScore:
        signals: list[str] = []
        weighted = 0.0
        if (
            incoming.provider == candidate.provider
            and incoming.provider_id
            and incoming.provider_id == candidate.provider_id
        ):
            signals.append("provider_id")
            return PlaceMatchScore(
                candidate_id=candidate.id,
                score=1.0,
                matched_signals=signals,
            )
        name = _similarity(incoming.name, candidate.name)
        if name:
            signals.append("name")
            weighted += name * 0.3
        address = _similarity(incoming.address or "", candidate.address or "")
        if address:
            signals.append("address")
            weighted += address * 0.25
        distance = _coordinate_similarity(incoming, candidate)
        if distance is not None:
            signals.append("coordinates")
            weighted += distance * 0.25
        website = _domain(incoming.website) and _domain(incoming.website) == _domain(
            candidate.website
        )
        if website:
            signals.append("website")
            weighted += 0.15
        phone = _digits(incoming.phone) and _digits(incoming.phone) == _digits(candidate.phone)
        if phone:
            signals.append("phone")
            weighted += 0.2
        # Keep missing signals as uncertainty; do not make two matching fields a perfect match.
        score = min(1.0, weighted / 0.95)
        return PlaceMatchScore(
            candidate_id=candidate.id,
            score=score,
            matched_signals=signals,
            ambiguous=0.45 <= score < 0.8,
        )

    def candidates(self, incoming: Place, existing: list[Place], *, limit: int = 5):
        scored = [
            PlaceMatchCandidate(place=item, match=self.score(incoming, item))
            for item in existing
        ]
        scored = sorted(
            scored, key=lambda item: (-item.match.score, item.place.name.lower())
        )[:limit]
        if len(scored) > 1 and scored[0].match.score - scored[1].match.score < 0.1:
            scored[0] = scored[0].model_copy(
                update={"match": scored[0].match.model_copy(update={"ambiguous": True})}
            )
        return scored


def normalize_name(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").casefold()).strip()


def _similarity(first: str, second: str) -> float:
    left, right = set(normalize_name(first).split()), set(normalize_name(second).split())
    return len(left & right) / len(left | right) if left and right else 0.0


def _coordinate_similarity(first: Place, second: Place) -> float | None:
    if None in (first.latitude, first.longitude, second.latitude, second.longitude):
        return None
    distance = (
        (first.latitude - second.latitude) ** 2 + (first.longitude - second.longitude) ** 2
    ) ** 0.5
    return max(0.0, 1 - distance / 0.01)


def _domain(value: str | None) -> str | None:
    if not value:
        return None
    return (urlparse(value).hostname or "").removeprefix("www.").casefold() or None


def _digits(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", value or "")
    return digits or None


__all__ = ["PlaceMatchCandidate", "PlaceMatchScore", "PlaceResolver", "normalize_name"]
