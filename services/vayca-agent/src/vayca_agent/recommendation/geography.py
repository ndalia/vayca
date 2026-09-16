"""Destination evidence shared by fresh retrieval and persisted day drafts."""

import math
import re
import unicodedata

_DURATION_SUFFIX = re.compile(
    r"\s+for\s+(?:about\s+|around\s+)?"
    r"(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:day|days|week|weeks|month|months)\b.*$",
    re.I,
)

_DESTINATION_SEPARATOR = re.compile(
    r"\s*(?:→|->|\+|\s+and\s+|\s+then\s+|\s+-\s+)\s*",
    re.I,
)

_BARE_HYPHEN_ROUTE_PARTS = {
    "amsterdam",
    "brussels",
    "da nang",
    "hanoi",
    "ho chi minh city",
    "london",
    "paris",
    "phuket",
    "thailand",
    "vietnam",
}


def destination_name(value):
    """Remove conversational trip duration text before geocoding a destination."""

    text = re.sub(r"\s+", " ", str(value or "")).strip(" ,")
    text = re.sub(r"\s+as\s+(?:the\s+)?destination\b.*$", "", text, flags=re.I)
    return _DURATION_SUFFIX.sub("", text).strip(" ,")


def split_destination_names(value):
    """Split an explicitly ordered multi-destination label without splitting city/country text."""

    text = destination_name(value)
    if not text:
        return []
    parts = [destination_name(part) for part in _DESTINATION_SEPARATOR.split(text)]
    if len(parts) == 1 and "-" in text:
        bare_parts = [destination_name(part) for part in re.split(r"\s*-\s*", text)]
        if len(bare_parts) > 1 and all(
            normalized(part) in _BARE_HYPHEN_ROUTE_PARTS for part in bare_parts
        ):
            parts = bare_parts
    parts = list(dict.fromkeys(part for part in parts if part))
    return parts if len(parts) > 1 else []


def normalized(value):
    return " ".join(
        re.findall(
            r"\w+",
            "".join(
                char
                for char in unicodedata.normalize("NFKD", (value or "").casefold())
                if not unicodedata.combining(char)
            ),
        )
    )


def inside_bounds(latitude, longitude, bounds):
    if not isinstance(bounds, dict):
        return False
    try:
        low, high = bounds["low"], bounds["high"]
        values = (
            latitude,
            longitude,
            low["latitude"],
            low["longitude"],
            high["latitude"],
            high["longitude"],
        )
        if any(type(value) not in (int, float) for value in values):
            return False
        return (
            -90 <= low["latitude"] <= latitude <= high["latitude"] <= 90
            and -180 <= low["longitude"] <= longitude <= high["longitude"] <= 180
        )
    except (KeyError, TypeError):
        return False


def expanded_bounds(bounds, padding_km=120):
    """Return a bounded nearby-search rectangle around a verified destination."""

    if not isinstance(bounds, dict):
        return None
    try:
        low, high = bounds["low"], bounds["high"]
        values = (
            low["latitude"],
            low["longitude"],
            high["latitude"],
            high["longitude"],
            padding_km,
        )
        if any(type(value) not in (int, float) for value in values) or padding_km < 0:
            return None
        center_lat = (low["latitude"] + high["latitude"]) / 2
        lat_padding = padding_km / 111
        lon_padding = padding_km / max(111 * abs(math.cos(math.radians(center_lat))), 1)
        return {
            "low": {
                "latitude": max(-90, low["latitude"] - lat_padding),
                "longitude": max(-180, low["longitude"] - lon_padding),
            },
            "high": {
                "latitude": min(90, high["latitude"] + lat_padding),
                "longitude": min(180, high["longitude"] + lon_padding),
            },
        }
    except (KeyError, TypeError):
        return None


def in_destination(option, destination):
    if not destination:
        return False
    scope = option.get("destination_scope")
    if scope:
        return normalized(scope.get("name", "")) == normalized(destination) and inside_bounds(
            option.get("latitude"), option.get("longitude"), scope.get("bounds")
        )
    # Older drafts have address evidence only. Unverified addresses stay out of the plan.
    city = normalized(destination).split(" france")[0].split(" united kingdom")[0]
    parts = [normalized(part) for part in re.split(r"[,;\n]", option.get("location") or "")]
    # Match the locality component, not a street named after another city.
    return bool(
        city
        and any(
            re.fullmatch(rf"(?:\d[\w -]* )?{re.escape(city)}(?: \d[\w -]*)?", part)
            for part in parts
        )
    )


def in_destination_or_day_trip(option, destination, *, allow_day_trips=False):
    return bool(destination) and (
        in_destination(option, destination) or (allow_day_trips and option.get("day_trip") is True)
    )
