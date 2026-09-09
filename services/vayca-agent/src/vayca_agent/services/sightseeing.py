"""Trip-scoped planning choices and source-backed geographic day drafts."""

import math
import re
from datetime import date, timedelta

from vayca_agent.recommendation.models import SightseeingPreferences

QUESTIONS = (
    {
        "key": "famous_share",
        "text": "What balance would you like between famous sights and less-known local places?",
        "options": ["80% famous", "50/50 mix", "20% famous"],
        "values": [0.8, 0.5, 0.2],
    },
    {
        "key": "stops_per_day",
        "text": "How many activities per day feels right, leaving room for meals and travel?",
        "options": ["2 · Relaxed", "3 · Balanced", "5 · Packed"],
        "values": [2, 3, 5],
    },
)


def question_for(answers):
    return next((q for q in QUESTIONS if q["key"] not in answers), None)


def parse_answer(question, text, choice=None):
    if choice is not None:
        return question["values"][choice] if 0 <= choice < 3 else None
    text = text.casefold().strip()
    for label, value in zip(question["options"], question["values"], strict=True):
        if text == label.casefold():
            return value
    if question["key"] == "famous_share":
        if text in {"mix", "balanced", "half and half", "50/50"}:
            return 0.5
        match = re.search(r"\b(\d{1,3})\s*%\s*(famous|niche|local)\b", text)
        match = match or re.fullmatch(r"(\d{1,3})\s*%?(?:\s+(famous|niche|local))?", text)
        if match and 0 <= int(match[1]) <= 100:
            share = int(match[1]) / 100
            return 1 - share if match[2] in {"niche", "local"} else share
    else:
        if text in {"relaxed", "balanced", "packed"}:
            return {"relaxed": 2, "balanced": 3, "packed": 5}[text]
        match = re.fullmatch(
            r"([1-6])(?:\s+(?:things|stops|activities))?(?:\s+(?:per|a) day)?", text
        )
        if match:
            return int(match[1])
    return None


def trip_days(view):
    start = date.fromisoformat(view["trip"]["starts_on"])
    end = date.fromisoformat(view["trip"]["ends_on"])
    count = (end - start).days + 1
    if not 1 <= count <= 30:
        raise ValueError("Please plan a trip of 1–30 days at a time.")
    return [(start + timedelta(days=i)).isoformat() for i in range(count)]


def _distance(a, b):
    # ponytail: straight-line grouping; use route durations when route data is available.
    lat1, lat2 = math.radians(a["latitude"]), math.radians(b["latitude"])
    dlat = lat2 - lat1
    dlon = math.radians(b["longitude"] - a["longitude"])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(h)))


def build_day_draft(options, view, preferences: SightseeingPreferences):
    """Group unique verified places; existing commitments consume daily capacity."""
    days = trip_days(view)
    existing = [i for i in view["items"] if i["status"] != "cancelled"]
    capacities = []
    for day in days:
        fixed = [i for i in existing if (i.get("starts_local") or "").startswith(day)]
        occupied = sum(i.get("kind") not in {"hotel", "transit"} for i in fixed)
        capacities.append((day, fixed, max(0, preferences.stops_per_day - occupied)))
    target = sum(capacity for _, _, capacity in capacities)
    known_titles = {i["title"].casefold().strip() for i in existing}
    candidates, seen = [], set()
    for index, option in enumerate(options):
        identity = option.get("place_id") or option["source_url"]
        if identity in seen or option["title"].casefold().strip() in known_titles:
            continue
        if option.get("latitude") is None or option.get("longitude") is None:
            continue
        seen.add(identity)
        candidates.append(index)
    famous = [i for i in candidates if options[i].get("discovery_lane") == "famous"]
    local = [i for i in candidates if i not in famous]
    famous_target = round(target * preferences.famous_share)
    chosen = famous[:famous_target] + local[: target - famous_target]
    chosen += [i for i in candidates if i not in chosen][: target - len(chosen)]
    reserves = [i for i in candidates if i not in chosen]
    draft = []
    for day, fixed, capacity in capacities:
        stops = []
        if capacity and chosen:
            # Prefer a group that fills the day over an isolated out-of-town attraction.
            seed = next(
                (
                    i
                    for i in chosen
                    if sum(_distance(options[i], options[j]) <= 8 for j in [*chosen, *reserves])
                    >= capacity
                ),
                chosen[0],
            )
            chosen.remove(seed)
            stops.append(seed)
        while stops and len(stops) < capacity:
            nearby = [i for i in chosen if _distance(options[stops[0]], options[i]) <= 8]
            if not nearby:
                nearby = [i for i in reserves if _distance(options[stops[0]], options[i]) <= 8]
            if not nearby:
                break
            nearest = min(nearby, key=lambda i: (_distance(options[stops[-1]], options[i]), i))
            stops.append(nearest)
            (chosen if nearest in chosen else reserves).remove(nearest)
        draft.append(
            {
                "date": day,
                "option_indices": stops,
                "existing_item_ids": [i["id"] for i in fixed],
                "unfilled_stops": capacity - len(stops),
            }
        )
    selected = [i for day in draft for i in day["option_indices"]]
    return {
        "days": draft,
        "preferences": preferences.model_dump(),
        "target_count": target,
        "planned_count": len(selected),
        "famous_count": sum(options[i].get("discovery_lane") == "famous" for i in selected),
        "notice": "Draft day order, grouped by approximate distance. Check opening hours and "
        "travel times before scheduling. Existing plans are preserved.",
    }
