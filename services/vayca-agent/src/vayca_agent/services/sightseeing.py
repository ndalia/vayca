"""Trip-scoped planning choices and source-backed geographic day drafts."""

import math
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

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
    {
        "key": "interests",
        "text": "What would you enjoy most: culture, food and local life, or outdoors? "
        "Tap one, or type a mix like ‘museums and food’ (or ‘a bit of everything’).",
        "options": ["Culture & history", "Food & local life", "Nature & views"],
        "values": [["culture"], ["food"], ["outdoors"]],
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
    if question["key"] == "interests":
        if text in {"mix", "a mix", "everything", "all", "all three", "a bit of everything"}:
            return ["culture", "food", "outdoors"]
        # Accept positive combinations, not inferred preferences from negation or unrelated text.
        aliases = {
            "culture": r"\b(?:culture|history|art|museums?|galleries|architecture)\b",
            "food": r"\b(?:food|markets?|cafes?|neighbou?rhoods?|local life)\b",
            "outdoors": r"\b(?:outdoors?|nature|parks?|gardens?|hiking|views?|beaches)\b",
        }
        selected = []
        remainder = text
        for interest, pattern in aliases.items():
            if re.search(pattern, text):
                selected.append(interest)
                remainder = re.sub(pattern, " ", remainder)
        words = set(re.findall(r"[a-z]+", remainder))
        fillers = {
            "i",
            "we",
            "like",
            "love",
            "prefer",
            "want",
            "enjoy",
            "and",
            "a",
            "mix",
            "of",
            "some",
            "please",
            "mostly",
        }
        return selected if selected and words <= fillers else None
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


def _opening_windows(option, day):
    """Regular weekly hours, not a promise about holidays or ticket availability."""
    hours = option.get("regular_opening_hours")
    periods = hours.get("periods") if isinstance(hours, dict) else None
    if not isinstance(periods, list):
        return [(0, 1440)], "unknown"
    windows = []
    weekday = (date.fromisoformat(day).weekday() + 1) % 7

    def minute(point):
        if "day" not in point:
            raise ValueError("Missing opening day")
        values = [point.get(key, 0) for key in ("day", "hour", "minute")]
        if any(type(v) is not int for v in values) or not all(
            0 <= v < bound for v, bound in zip(values, (7, 24, 60), strict=True)
        ):
            raise ValueError("Invalid opening point")
        return values[0] * 1440 + values[1] * 60 + values[2]

    try:
        for period in periods:
            opened = minute(period["open"])
            if "close" not in period:
                if opened == 0:
                    return [(0, 1440)], "regular_hours"
                raise ValueError("Incomplete opening period")
            closed = minute(period["close"])
            if closed <= opened:
                closed += 7 * 1440
            for offset in (-7 * 1440, 0, 7 * 1440):
                start = max(0, opened + offset - weekday * 1440)
                end = min(1440, closed + offset - weekday * 1440)
                if start < end:
                    windows.append((start, end))
    except (KeyError, TypeError, ValueError, AttributeError):
        return [(0, 1440)], "unknown"
    return sorted(windows), "regular_hours"


def _visit_minutes(option):
    # ponytail: category estimates; replace with user/venue durations when available.
    categories = set(option.get("categories") or [])
    if categories & {"amusement_park", "theme_park", "zoo"}:
        return 300
    if categories & {"museum", "art_gallery", "aquarium"}:
        return 120
    return 60


def _busy_windows(existing, day, timezone):
    midnight = datetime.fromisoformat(day)
    fixed, busy, warnings = [], [], []
    for item in existing:
        if item.get("kind") == "hotel":
            continue  # A hotel stay is not an all-day appointment.
        points = []
        for edge in ("starts", "ends"):
            value = item.get(edge + "_at") if timezone else None
            if value:
                point = datetime.fromisoformat(value).astimezone(ZoneInfo(timezone))
                point = point.replace(tzinfo=None)
            else:
                value = item.get(edge + "_local")
                point = datetime.fromisoformat(value) if value else None
            points.append(point)
        start, end = points
        if start is None:
            continue
        missing_end = end is None or end <= start
        if missing_end:
            end = start + timedelta(hours=24 if item.get("kind") == "flight" else 1)
        before, after = (120, 60) if item.get("kind") == "flight" else (30, 30)
        lower = (start - midnight).total_seconds() / 60 - before
        upper = (end - midnight).total_seconds() / 60 + after
        if lower < 1440 and upper > 0:
            fixed.append(item)
            busy.append((max(0, lower), min(1440, upper)))
            if missing_end:
                warnings.append(
                    "An existing plan has no end time; its reserved time needs confirmation."
                )
    if fixed:
        warnings.append("Travel to existing bookings is unknown; buffers are estimates.")
    if not any(i.get("kind") == "dining" for i in fixed):
        busy.append((750, 810))  # Keep a lunch break unless a meal is already planned.
    return fixed, sorted(busy), warnings


def _fit_stop(option, day, earliest, busy):
    windows, status = _opening_windows(option, day)
    duration = _visit_minutes(option)
    for opened, closed in windows:
        start = max(540, earliest, opened)
        for lower, upper in busy:
            if start < upper and start + duration > lower:
                start = upper
        if start + duration <= min(1080, closed):
            return int(start), duration, status
    return None


def build_day_draft(options, view, preferences: SightseeingPreferences):
    """Group unique verified places; existing commitments consume daily capacity."""
    days = trip_days(view)
    existing = [i for i in view["items"] if i["status"] != "cancelled"]
    capacities = []
    for day in days:
        fixed, busy, warnings = _busy_windows(existing, day, view["trip"].get("timezone"))
        occupied = sum(i.get("kind") not in {"hotel", "transit"} for i in fixed)
        capacities.append(
            (day, fixed, max(0, preferences.stops_per_day - occupied), busy, warnings)
        )
    target = sum(capacity for _, _, capacity, _, _ in capacities)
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
    for day, fixed, capacity, busy, warnings in capacities:
        stops, schedule = [], []
        cursor = 540
        while len(stops) < capacity:
            fits = []
            for pool in (chosen, reserves):
                for index in pool:
                    option = options[index]
                    if stops and _distance(options[stops[0]], option) > 8:
                        continue
                    # ponytail: buffered walking estimate, not a fetched route or transit ETA.
                    travel = (
                        math.ceil(_distance(options[stops[-1]], option) * 1.3 / 4 * 60) + 10
                        if stops
                        else 0
                    )
                    fit = _fit_stop(option, day, cursor + travel, busy)
                    if fit:
                        neighbors = sum(
                            _distance(option, options[j]) <= 8 for j in [*chosen, *reserves]
                        )
                        fits.append(
                            (fit[0], not stops and neighbors < capacity, travel, index, fit)
                        )
                if fits:
                    break
            if not fits:
                break
            _, _, travel, index, (start, duration, hours) = min(fits)
            transfer_unknown = not stops or (
                bool(fixed) and any(cursor < upper and start >= lower for lower, upper in busy)
            )
            stops.append(index)
            (chosen if index in chosen else reserves).remove(index)
            cursor = start + duration
            schedule.append(
                {
                    "option_index": index,
                    "starts_local": f"{day}T{start // 60:02d}:{start % 60:02d}",
                    "ends_local": f"{day}T{cursor // 60:02d}:{cursor % 60:02d}",
                    "visit_minutes": duration,
                    "travel_minutes": None if transfer_unknown else travel,
                    "travel_source": "unknown_transfer" if transfer_unknown else "estimated_walk",
                    "hours_status": hours,
                }
            )
        if any(s["hours_status"] == "unknown" for s in schedule):
            warnings.append("Opening hours are missing for some stops.")
        draft.append(
            {
                "date": day,
                "option_indices": stops,
                "existing_item_ids": [i["id"] for i in fixed],
                "unfilled_stops": capacity - len(stops),
                "schedule": schedule,
                "warnings": warnings,
            }
        )
    selected = [i for day in draft for i in day["option_indices"]]
    return {
        "days": draft,
        "preferences": preferences.model_dump(),
        "interest_summary": ", ".join(
            {
                "culture": "culture & history",
                "food": "food & local life",
                "outdoors": "nature & views",
            }[interest]
            for interest in preferences.interests
        ),
        "target_count": target,
        "planned_count": len(selected),
        "famous_count": sum(options[i].get("discovery_lane") == "famous" for i in selected),
        "notice": "Provisional 9am–6pm plan in the trip's timezone, with a meal break. "
        "Visit lengths and walking times are estimates; regular opening hours are checked when "
        "available. Confirm holiday hours, tickets and travel before booking. "
        "Existing plans are preserved.",
    }
