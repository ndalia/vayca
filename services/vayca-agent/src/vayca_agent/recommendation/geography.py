"""Destination evidence shared by fresh retrieval and persisted day drafts."""

import re
import unicodedata

_DURATION_SUFFIX = re.compile(
    r"\s+for\s+(?:about\s+|around\s+)?"
    r"(?:\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(?:day|days|week|weeks|month|months)\b.*$",
    re.I,
)


def destination_name(value):
    """Remove conversational trip duration text before geocoding a destination."""

    text = re.sub(r"\s+", " ", str(value or "")).strip(" ,")
    text = re.sub(r"\s+as\s+(?:the\s+)?destination\b.*$", "", text, flags=re.I)
    return _DURATION_SUFFIX.sub("", text).strip(" ,")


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
