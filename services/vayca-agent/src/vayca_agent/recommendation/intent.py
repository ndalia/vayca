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

_BROAD_SIGHTSEEING_CUES = (
    "things to do",
    "sightseeing",
    "what should",
    "what can",
    "what's there to do",
    "what is there to do",
    "what's worth",
    "whats worth",
    "must see",
    "must-see",
    "must do",
    "must-do",
    "attractions",
    "top attractions",
    "main attractions",
    "top things",
    "famous",
    "iconic",
    "classic",
    "best of",
    "highlights",
    "sights",
    "landmarks",
    "places to visit",
    "first time",
    "bucket list",
    "recommend",
    "recommendations",
    "recs",
    "ideas",
    "inspiration",
    "itinerary",
    "plan my trip",
    "plan a trip",
    "plan something",
    "something fun",
    "somewhere fun",
)
_SPECIFIC_ACTIVITY_CUES = (
    "restaurant",
    "dinner",
    "lunch",
    "breakfast",
    "eat",
    "dine",
    "food",
    "cafe",
    "bar",
    "shopping",
    "shop",
    "nightlife",
    "club",
    "museum",
    "gallery",
    "theater",
    "theatre",
    "concert",
    "hike",
    "hiking",
    "beach",
    "park",
    "spa",
)
_LOGISTICS_CUES = (
    "flight",
    "airport",
    "transfer",
    "transit",
    "hub",
    "car rental",
    "hotel",
    "weather",
    "forecast",
    "status",
    "delay",
    "route",
)


def is_trip_planning_request(query: str) -> bool:
    """Possessive trip planning refers to an existing trip, not a new booking."""
    return bool(
        re.search(
            r"\b(?:plan|organize|map out)\s+(?:my|our|the|this|that)\s+"
            r"(?:(?!new\b|another\b|separate\b)[\w-]+\s+){0,5}(?:trip|vacation|itinerary)\b",
            query,
            re.I,
        )
    )


def is_broad_sightseeing_request(query: str) -> bool:
    """Identify broad sightseeing asks that need a destination starter set."""

    lowered = " ".join(query.casefold().replace("’", "'").split())
    if is_trip_planning_request(lowered) or re.search(
        r"\b(?:full|whole|complete|day.by.day) itinerary\b", lowered
    ):
        return True

    def present(cue: str) -> bool:
        return bool(re.search(rf"(?<!\w){re.escape(cue)}(?!\w)", lowered))

    if any(present(cue) for cue in (*_SPECIFIC_ACTIVITY_CUES, *_LOGISTICS_CUES)):
        return False
    return any(present(cue) for cue in _BROAD_SIGHTSEEING_CUES)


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


__all__ = ["is_broad_sightseeing_request", "parse_recommendation_query"]
