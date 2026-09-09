"""Small deterministic query parser; hard constraints stay separate from taste."""

from __future__ import annotations

import re

from .models import RecommendationConstraints, RecommendationIntent

_CUISINES = {
    "italian",
    "japanese",
    "sushi",
    "thai",
    "mexican",
    "indian",
    "french",
    "korean",
    "mediterranean",
    "chinese",
    "vietnamese",
    "spanish",
}
_VIBES = {"cute", "romantic", "casual", "cozy", "lively", "quiet", "touristy"}
_DIETARY = {
    "vegetarian": "vegetarian",
    "vegan": "vegan",
    "gluten-free": "gluten-free",
    "gluten free": "gluten-free",
    "halal": "halal",
    "kosher": "kosher",
}


def parse_recommendation_query(
    query: str,
) -> tuple[RecommendationIntent, RecommendationConstraints]:
    """Extract only high-confidence terms; the original request remains authoritative."""

    lowered = query.casefold()
    cuisines = sorted(
        {value for value in _CUISINES if re.search(rf"\b{re.escape(value)}\b", lowered)}
    )
    dietary = sorted(
        {
            value
            for phrase, value in _DIETARY.items()
            if re.search(rf"\b{re.escape(phrase)}\b", lowered)
        }
    )
    vibes = sorted({value for value in _VIBES if re.search(rf"\b{re.escape(value)}\b", lowered)})
    price_max = None
    if any(term in lowered for term in ("cheap", "budget", "inexpensive", "value")):
        price_max = 1
    elif any(term in lowered for term in ("not super expensive", "not too expensive")):
        price_max = 2
    elif any(term in lowered for term in ("mid-range", "mid range", "moderate")):
        price_max = 2
    elif any(term in lowered for term in ("splurge", "luxury", "fine dining")):
        price_max = 4
    minutes = re.search(r"(?:within|under|max(?:imum)?|only)\s+(\d+)\s+minutes?", lowered)
    terms = [
        token
        for token in re.findall(r"[a-z][a-z-]+", lowered)
        if token not in cuisines and token not in vibes and token not in _DIETARY
    ]
    intent = RecommendationIntent(
        raw_query=query,
        terms=list(dict.fromkeys(terms))[:30],
        cuisines=cuisines,
        vibes=vibes,
    )
    constraints = RecommendationConstraints(
        dietary_required=dietary,
        price_max=price_max,
        max_travel_minutes=int(minutes.group(1)) if minutes else None,
    )
    return intent, constraints


__all__ = ["parse_recommendation_query"]
