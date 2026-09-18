"""Trip-scoped planning choices and source-backed geographic day drafts."""

import math
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from vayca_agent.recommendation.geography import (
    in_destination_or_day_trip,
    normalized,
    split_destination_names,
)
from vayca_agent.recommendation.models import SightseeingPreferences

QUESTIONS = (
    {
        "key": "famous_share",
        "text": "What balance would you like between famous sights and less-known local places?",
        "options": ["Mostly famous sights", "A mix of both", "Mostly local spots"],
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
    {
        "key": "food_preferences",
        "text": "What food would you enjoy? Name cuisines and dietary needs "
        "and tell me which meal stops you want: breakfast, lunch, dinner, or coffee "
        "(up to 200 characters). If you don't specify, I'll include lunch and dinner. "
        "Say skip meals if you want to keep food open. "
        "Confirm allergies with each venue.",
        "options": ["Local food", "Vegetarian", "Skip meal stops"],
        "values": ["local food", "vegetarian", "skip meal stops"],
        "free_text": True,
    },
    {
        "key": "transport_mode",
        "text": "How would you like to get around? Choose walking, public transit, "
        "or taxi/rideshare. "
        "You can also type metro/subway or bus. Times will be estimates, not live directions.",
        "options": ["Walking", "Transit + walking", "Taxi/rideshare"],
        "values": ["walking", "transit", "driving"],
        "free_text": True,
    },
    {
        "key": "must_see",
        "text": "Any places you really want included? List up to eight names separated by commas, "
        "or choose no must-sees. I'll prioritize them and flag anything I cannot fit or verify.",
        "options": ["No must-sees"],
        "values": [[]],
        "free_text": True,
    },
    {
        "key": "walking_style",
        "text": "How should I group your stops? Keep each day in one walkable cluster, "
        "mix nearby clusters, or spread out for the best individual picks?",
        "options": [
            "One walkable cluster",
            "Mix nearby clusters",
            "Spread out",
        ],
        "values": ["clustered", "mixed", "spread"],
    },
    {
        "key": "max_walk_minutes",
        "text": "How much walking between stops feels comfortable on a typical day?",
        "options": ["Up to 10 minutes", "Up to 20 minutes", "30 minutes or more"],
        "values": [10, 20, 30],
    },
    {
        "key": "metro_preference",
        "text": "When should I use the metro or other transit?",
        "options": [
            "For longer gaps",
            "When hot or tiring",
            "Save time",
            "Only when needed",
        ],
        "values": ["longer_gaps", "hot_tired", "time_saver", "rarely"],
    },
    {
        "key": "neighborhood_strategy",
        "text": "Should I keep each day in one neighborhood, use a couple of areas, "
        "or move around the whole city?",
        "options": [
            "One neighborhood",
            "A few nearby areas",
            "Anywhere in the city",
        ],
        "values": ["one_area", "few_areas", "whole_city"],
    },
    {
        "key": "shopping_interests",
        "text": "Do you have shopping spots or things you want to shop for? "
        "Name them, or say no shopping planned.",
        "options": ["No shopping planned"],
        "values": [""],
        "free_text": True,
    },
    {
        "key": "day_trip_preference",
        "text": (
            "Should I keep the plan within the destination, or include nearby day trips "
            "that may take up to about two hours each way? I will only add them if you choose. "
            "If you are combining cities or countries, choose that and name the stops in order "
            "(for example, Paris and London)."
        ),
        "options": ["Keep it here", "Include day trips", "Combine cities"],
        "values": ["stay_local", "include_day_trips", "choose_destinations"],
    },
)

MEAL_LOCATION_QUESTION = {
    "key": "meal_location_preference",
    "text": (
        "Should meal stops stay close to that day's activities, or should I prioritize "
        "destination restaurants even when they require a detour?"
    ),
    "options": ["Near activities", "Destination picks"],
    "values": ["near_activities", "destination_restaurants"],
}

CONVERSATIONAL_QUESTION = {
    "key": "plan_description",
    "text": (
        "In your own words, what makes a good day for you? You can say "
        "‘I like markets, quiet cafés, design shops, and time to wander.’"
    ),
    "options": ["Surprise me"],
    "values": ["surprise me"],
    "free_text": True,
}

VEGETARIAN_QUESTIONS = (
    {
        "key": "vegetarian_scope",
        "text": (
            "For vegetarian dining, should I choose only fully vegetarian or vegan restaurants, "
            "or places with good vegetarian options?"
        ),
        "options": [
            "Pure veg/vegan only",
            "Good veg options",
        ],
        "values": ["strict", "options"],
    },
    {
        "key": "local_cuisine",
        "text": (
            "Do you still prefer local cuisine, adapted to your dietary needs, or should I keep "
            "the menu open?"
        ),
        "options": ["Yes, local cuisine", "Open to anything", "No preference"],
        "values": ["local", "open", "none"],
    },
)

# Curated Paris starting choices, not a claim about live availability.
# https://parisjetaime.com/eng/ (official tourist office, checked September 2026).
PARIS_SIGHTS = [
    "Eiffel Tower",
    "Louvre Museum",
    "Notre-Dame de Paris",
    "Montmartre",
    "Musée d’Orsay",
    "Arc de Triomphe",
]

_ROUTE_SUGGESTIONS = {
    "paris": (
        ("Paris", "London"),
        ("Paris", "Brussels"),
        ("Paris", "Amsterdam"),
    ),
    "vietnam": (
        ("Hanoi", "Da Nang", "Ho Chi Minh City"),
        ("Hanoi", "Ha Long Bay", "Hoi An"),
    ),
    "thailand": (
        ("Bangkok", "Chiang Mai", "Phuket"),
        ("Bangkok", "Krabi", "Chiang Mai"),
    ),
    "greece": (
        ("Athens", "Santorini"),
        ("Athens", "Naxos", "Santorini"),
        ("Athens", "Thessaloniki"),
    ),
}

_COUNTRY_DESTINATIONS = {"greece", "thailand", "vietnam"}


def is_country_destination(destination):
    return normalized(destination) in _COUNTRY_DESTINATIONS


def destination_route_suggestions(destination):
    """Return small, recognizable route starters for the questionnaire."""

    if set(map(normalized, split_destination_names(destination))) == {"vietnam", "thailand"}:
        return (
            ("Hanoi", "Bangkok"),
            ("Hanoi", "Ho Chi Minh City", "Bangkok"),
            ("Da Nang", "Bangkok", "Chiang Mai"),
        )
    return _ROUTE_SUGGESTIONS.get(normalized(destination), ())


def destination_legs_question(destination):
    suggestions = destination_route_suggestions(destination)
    countries = is_country_destination(destination) or any(
        normalized(leg) in {"vietnam", "thailand"}
        for leg in (split_destination_names(destination) or [destination])
    )
    suggestions = suggestions[: 3 if countries else 2]
    text = (
        f"{destination} covers multiple places. Should I choose the cities for this itinerary, "
        "or would you rather name the cities in order?"
        if countries
        else "Which cities should this one itinerary cover? Name them in order, "
        "or ask me to suggest a route."
    )
    hint = (
        " Route ideas: "
        + "; ".join(f"{index + 1}. " + " → ".join(route) for index, route in enumerate(suggestions))
        + "."
        if suggestions
        else " Name the cities or countries in order; I will search each leg separately."
    )
    return {
        "key": "destination_legs",
        "text": text,
        "options": ([] if countries else ["Stay here"])
        + [f"Route {index + 1}" for index in range(len(suggestions))],
        "values": ([] if countries else [[]]) + [list(route) for route in suggestions],
        "free_text": True,
        "choice_hint": hint,
        "base_destination": destination,
        "suggestions": [list(route) for route in suggestions],
    }


def parse_destination_legs(text, destination="", question=None):
    """Parse an explicit ordered city/country list, keeping ambiguity out of taste fields."""

    original = str(text or "").strip()
    lowered = original.casefold()
    if lowered in {"stay here", "keep it here", "stay local", "same destination"}:
        return []
    question = question or {}
    suggestions = question.get("suggestions") or destination_route_suggestions(destination)
    if re.search(
        r"\b(?:suggest|give|show|offer)\b.{0,30}\b(?:route|cities?|options?)\b",
        original,
        re.I,
    ):
        if is_country_destination(destination) and suggestions:
            return list(suggestions[0])
        return None
    cue = bool(question) or bool(
        re.search(
            r"\b(?:combine|combining|multi[- ]?city|cities|countries|route|between|then|"
            r"visit|travel|go)\b",
            original,
            re.I,
        )
    )
    known = {normalized(destination)}
    for route in suggestions:
        known.update(normalized(part) for part in route)
    bare_route = split_destination_names(original)
    if len(bare_route) > 1 and (
        all(normalized(part) in known for part in bare_route)
        or ("-" in original and re.fullmatch(r"[\w .-]+", original))
    ):
        return bare_route
    if not cue and sum(bool(name and name in normalized(original)) for name in known) < 2:
        return None
    value = re.sub(
        r"^.*?\b(?:combine|combining|multi[- ]?city|route through|between)\b\s*",
        "",
        original,
        flags=re.I,
    )
    value = re.sub(
        r"^(?:i|we)\s+(?:want|would like|plan|am planning|could do|can do|am doing|"
        r"am going to|will(?: visit)?)\s+",
        "",
        value,
        flags=re.I,
    )
    value = re.sub(r"^(?:(?:to\s+)?(?:visit|go to|travel to)\s+)", "", value, flags=re.I)
    value = re.sub(r"\b(?:cities|countries|trip|itinerary|route)\b\s*:?", "", value, flags=re.I)
    parts = [
        part.strip(" .,!?:;\t")
        for part in re.split(
            r"\s*(?:→|->|\+|,|;|\s+and\s+|\s+then\s+|\s+-\s+)\s*",
            value,
            flags=re.I,
        )
    ]
    if len(parts) == 1:
        bare_route = split_destination_names(parts[0])
        if len(bare_route) > 1:
            parts = bare_route
    cleaned = []
    for part in parts:
        part = re.sub(r"^(?:to|in|for|from|the)\s+", "", part, flags=re.I)
        part = re.sub(r"\s+(?:please|route|trip|itinerary)$", "", part, flags=re.I).strip()
        if part and len(part) <= 100:
            cleaned.append(part)
    cleaned = list(dict.fromkeys(cleaned))
    interests_question = next(item for item in QUESTIONS if item["key"] == "interests")
    if any(parse_answer(interests_question, part) is not None for part in cleaned):
        return None
    return cleaned if 2 <= len(cleaned) <= 6 else None


def _is_vegetarian_food(value):
    text = str(value or "").casefold()
    return bool(re.search(r"\b(?:vegetarian|vegan)\b", text)) and not re.search(
        r"\b(?:no|not|without|avoid)\s+(?:strictly\s+)?(?:vegetarian|vegan)\b", text
    )


def planning_questions(destination="", answers=None):
    questions = [dict(question) for question in QUESTIONS]
    if (
        answers is not None
        and is_country_destination(destination)
        and "destination_legs" not in answers
    ):
        questions.insert(0, destination_legs_question(destination))
    if answers is not None:
        food = answers.get("food_preferences")
        if food and food != "skip meal stops":
            insert_at = (
                next(
                    index
                    for index, question in enumerate(questions)
                    if question["key"] == "food_preferences"
                )
                + 1
            )
            follow_ups = (
                list(VEGETARIAN_QUESTIONS)
                if _is_vegetarian_food(food)
                else [VEGETARIAN_QUESTIONS[1]]
            )
            questions[insert_at:insert_at] = [dict(question) for question in follow_ups]
            insert_at += len(follow_ups)
            questions[insert_at:insert_at] = [dict(MEAL_LOCATION_QUESTION)]
        if answers.get("day_trip_preference") == "choose_destinations":
            questions.append(destination_legs_question(destination))
    style_index = next(
        index for index, question in enumerate(questions) if question["key"] == "walking_style"
    )
    questions.insert(style_index, dict(CONVERSATIONAL_QUESTION))
    if normalized(destination) in {"paris", "paris france"}:
        transport = next(question for question in questions if question["key"] == "transport_mode")
        must_see = next(question for question in questions if question["key"] == "must_see")
        transport["text"] = (
            "Paris has Métro and bus networks. Would you prefer walking, "
            "Métro/bus + walking, or taxi/rideshare? You can type metro or bus. "
            "Times are estimates."
        )
        transport["options"] = ["Walking", "Métro/bus + walking", "Taxi/rideshare"]
        must_see["suggestions"] = PARIS_SIGHTS
        must_see["choice_hint"] = (
            " Common Paris choices: "
            + "; ".join(f"{i}. {name}" for i, name in enumerate(PARIS_SIGHTS, 1))
            + ". Reply with names or numbers, such as 1, 2, 5."
        )
    return questions


def question_for(answers, destination=""):
    if any(
        normalized(leg) in {"vietnam", "thailand"} for leg in answers.get("destination_legs", [])
    ):
        return destination_legs_question(" and ".join(answers["destination_legs"]))
    return next(
        (q for q in planning_questions(destination, answers) if q["key"] not in answers),
        None,
    )


def parse_answer(question, text, choice=None):
    if choice is not None:
        return question["values"][choice] if 0 <= choice < len(question["values"]) else None
    original = text.strip()
    text = original.casefold()
    if text in {"cancel", "cancel planning", "never mind"}:
        return None
    for label, value in zip(question["options"], question["values"], strict=True):
        if text == label.casefold():
            return value
    if question["key"] == "confirmation":
        return {
            "yes": "build",
            "ok": "build",
            "build": "build",
            "change": "change",
            "pause": "pause",
            "no": "pause",
        }.get(text)
    if question["key"] == "food_preferences":
        if text in {
            "no",
            "none",
            "skip",
            "skip meals",
            "no food",
            "no meals",
            "no meal stops",
        }:
            return "skip meal stops"
        return original if 1 <= len(original) <= 200 else None
    if question["key"] == "shopping_interests":
        if text in {"no", "none", "skip", "no shopping", "no shopping planned"}:
            return ""
        return original if 1 <= len(original) <= 300 else None
    if question["key"] == "day_trip_preference":
        if text in {"no", "here", "keep it here", "stay local", "stay in the city"}:
            return "stay_local"
        if re.search(r"\b(?:combine|combining|multi[- ]?city|cities|countries|route)\b", text):
            return "choose_destinations"
        if re.search(r"\b(?:day trips?|outside|nearby towns?|elsewhere)\b", text):
            return "include_day_trips"
        return None
    if question["key"] == "destination_legs":
        return parse_destination_legs(
            original,
            question.get("base_destination", ""),
            question,
        )
    if question["key"] == "meal_location_preference":
        if re.search(r"near|close|activity|activities", text):
            return "near_activities"
        if re.search(r"destination|detour|citywide|anywhere", text):
            return "destination_restaurants"
        return None
    if question["key"] == "vegetarian_scope":
        if _is_vegetarian_food(text) and re.search(r"\b(?:pure|strict|only|fully)\b", text):
            return "strict"
        if _is_vegetarian_food(text) and re.search(
            r"\b(?:option|options|good|regular|restaurant|restaurants)\b", text
        ):
            return "options"
    if question["key"] == "local_cuisine":
        if re.search(r"\b(?:no|not|without)\b.*\blocal\b", text):
            return "none"
        if re.search(r"\blocal\b", text):
            return "local"
        if re.search(r"\b(?:open|anything|any|no preference)\b", text):
            return "open" if "no preference" not in text else "none"
    if question["key"] == "walking_style":
        if re.search(r"\bcluster", text):
            return "clustered"
        if re.search(r"\bmix", text):
            return "mixed"
        if re.search(r"\bspread\b|best picks", text):
            return "spread"
    if question["key"] == "metro_preference":
        if re.search(r"longer gaps?|long distance", text):
            return "longer_gaps"
        if re.search(r"hot|tiring|tired|long walk", text):
            return "hot_tired"
        if re.search(r"save(?:s)? time|time saver", text):
            return "time_saver"
        if re.search(r"necessary|rarely|only when needed", text):
            return "rarely"
    if question["key"] == "neighborhood_strategy":
        if re.search(r"one (?:neighborhood|area)", text):
            return "one_area"
        if re.search(r"(?:couple|few) (?:of )?(?:nearby )?(?:areas?|neighborhoods?)", text):
            return "few_areas"
        if re.search(r"anywhere|whole city", text):
            return "whole_city"
    if question["key"] == "plan_description":
        if text in {"no", "none", "skip", "surprise me"}:
            return "surprise me"
        return original if 1 <= len(original) <= 500 else None
    if question["key"] == "transport_mode":
        return {
            "walk": "walking",
            "walking": "walking",
            "public transit": "transit",
            "transit": "transit",
            "subway": "metro",
            "metro": "metro",
            "métro": "metro",
            "bus": "bus",
            "uber": "driving",
            "taxi": "driving",
            "rideshare": "driving",
            "car": "driving",
        }.get(text)
    if question["key"] == "must_see":
        if text in {"none", "no", "skip", "no must-sees"}:
            return []
        names = [name.strip() for name in re.split(r"[,;\n]", original) if name.strip()]
        suggestions = question.get("suggestions", [])
        if names and all(name.isdecimal() for name in names):
            return (
                [suggestions[int(name) - 1] for name in names]
                if all(1 <= int(name) <= len(suggestions) for name in names)
                else None
            )
        return (
            list(dict.fromkeys(names))
            if 1 <= len(names) <= 8 and all(len(name) <= 100 for name in names)
            else None
        )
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
    if question["key"] == "stops_per_day":
        if text in {"relaxed", "balanced", "packed"}:
            return {"relaxed": 2, "balanced": 3, "packed": 5}[text]
        match = re.fullmatch(
            r"([1-6])(?:\s+(?:things|stops|activities))?(?:\s+(?:per|a) day)?", text
        )
        if match:
            return int(match[1])
    return None


def meal_slots_from_text(text: str, *, default: bool = True) -> list[str]:
    """Extract meal coverage without treating a venue suggestion as a commitment."""

    lowered = text.casefold()
    if re.search(r"\b(?:skip|no|without)\s+(?:meal|meals|food|meal stops?)\b", lowered):
        return []
    slots = [
        slot
        for slot, pattern in (
            ("breakfast", r"\bbreakfast\b"),
            ("lunch", r"\blunch\b"),
            ("dinner", r"\bdinner\b"),
            ("coffee", r"\b(?:coffee|cafe|café)\b"),
        )
        if re.search(pattern, lowered)
    ]
    if slots:
        return slots
    return ["lunch", "dinner"] if default else ["lunch"]


def trip_days(view):
    start = date.fromisoformat(view["trip"]["starts_on"])
    end = date.fromisoformat(view["trip"]["ends_on"])
    count = (end - start).days + 1
    if not 1 <= count <= 30:
        raise ValueError("Please plan a trip of 1–30 days at a time.")
    return [(start + timedelta(days=i)).isoformat() for i in range(count)]


def _destination_legs(view, preferences):
    destination = view["trip"].get("destination") or ""
    explicit = [str(leg).strip() for leg in preferences.destination_legs if str(leg).strip()]
    if len(explicit) > 1:
        return explicit
    inferred = split_destination_names(destination)
    return inferred if len(inferred) > 1 else ([destination] if destination else [])


def _option_leg_index(option, legs, *, allow_day_trips=False):
    if not legs:
        return None
    explicit = normalized(option.get("destination_leg") or "")
    if explicit:
        for index, leg in enumerate(legs):
            if explicit == normalized(leg):
                return (
                    index
                    if in_destination_or_day_trip(option, leg, allow_day_trips=allow_day_trips)
                    else None
                )
    for index, leg in enumerate(legs):
        if in_destination_or_day_trip(option, leg, allow_day_trips=False):
            return index
    return None


def _leg_day_indices(days, leg_count):
    if leg_count > len(days):
        raise ValueError(
            "Choose fewer cities or add dates: each destination needs at least one day."
        )
    if leg_count <= 1:
        return [0 for _ in days]
    return [min(leg_count - 1, index * leg_count // len(days)) for index in range(len(days))]


def _destination_timezone(destination, fallback=None):
    from .trip_intake import destination_timezone

    timezone = destination_timezone(destination)
    return timezone if timezone != "UTC" else fallback


def _distance(a, b):
    # ponytail: straight-line grouping; use route durations when route data is available.
    lat1, lat2 = math.radians(a["latitude"]), math.radians(b["latitude"])
    dlat = lat2 - lat1
    dlon = math.radians(b["longitude"] - a["longitude"])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371 * 2 * math.asin(min(1, math.sqrt(h)))


def _option_identity_keys(option, leg_index):
    """Return provider and title/coordinate identities for one sourced option."""

    keys = set()
    source_url = normalized(str(option.get("source_url") or ""))
    if source_url:
        keys.add(("source", leg_index, source_url))
    place_id = normalized(str(option.get("place_id") or option.get("google_place_id") or ""))
    if place_id:
        keys.add(("place", leg_index, place_id))
    title = normalized(str(option.get("title") or ""))
    try:
        latitude = round(float(option["latitude"]), 3)
        longitude = round(float(option["longitude"]), 3)
    except (KeyError, TypeError, ValueError):
        latitude = longitude = None
    if title and latitude is not None and longitude is not None:
        # ponytail: rounded coordinates catch the same venue under provider aliases.
        keys.add(("title-point", leg_index, title, latitude, longitude))
    return keys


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
    if option.get("day_trip") is True:
        return 300
    categories = set(option.get("categories") or [])
    if categories & {"amusement_park", "theme_park", "zoo"}:
        return 300
    if categories & {"museum", "art_gallery", "aquarium"}:
        return 120
    return 60


def _meal_window(slot):
    return {
        "breakfast": (450, 570),
        "lunch": (720, 840),
        "coffee": (900, 990),
        "dinner": (1110, 1290),
    }[slot]


def _open_meal_window(day, slot):
    start, end = _meal_window(slot)
    return {
        "kind": "dining",
        "meal": slot,
        "title": f"Open {slot} window",
        "starts_local": f"{day}T{start // 60:02d}:{start % 60:02d}",
        "ends_local": f"{day}T{end // 60:02d}:{end % 60:02d}",
        "visit_minutes": end - start,
        "travel_minutes": None,
        "travel_source": "unknown_transfer",
        "travel_mode": None,
        "open_window": True,
    }


def _busy_windows(existing, day, timezone, include_meals=False, meal_slots=None):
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
        slots = meal_slots or (["lunch"] if include_meals else [])
        if slots:
            busy.extend(
                _meal_window(slot) for slot in slots if slot in {"breakfast", "lunch", "coffee"}
            )
        else:
            busy.append((750, 810))  # Keep the legacy midday breathing room.
    return fixed, sorted(busy), warnings


def _fit_stop(option, day, earliest, busy, *, latest=1080, day_start=540):
    windows, status = _opening_windows(option, day)
    duration = _visit_minutes(option)
    if option.get("day_trip") is True:
        # A day trip is one full-day block; its meal break happens within the outing.
        busy = [window for window in busy if window not in {(720, 840), (750, 810)}]
    for opened, closed in windows:
        start = max(day_start, earliest, opened)
        for lower, upper in busy:
            if start < upper and start + duration > lower:
                start = upper
        if start + duration <= min(latest, closed):
            return int(start), duration, status
    return None


def leg_mode(a, b, mode):
    return "walking" if mode in {"transit", "metro", "bus"} and _distance(a, b) <= 0.8 else mode


def travel_minutes(a, b, mode):
    # ponytail: geographic estimates plus buffers; use dated route ETAs when available.
    mode = leg_mode(a, b, mode)
    speed, buffer = {
        "walking": (4, 10),
        "transit": (18, 15),
        "metro": (20, 15),
        "bus": (12, 15),
        "driving": (20, 10),
    }[mode]
    return math.ceil(_distance(a, b) * 1.3 / speed * 60) + buffer


def preferred_leg_mode(a, b, preferences: SightseeingPreferences):
    """Choose a leg mode from the user's walking and transit preferences."""

    walking = travel_minutes(a, b, "walking")
    if preferences.transport_mode == "walking":
        if preferences.metro_preference == "rarely" or walking <= preferences.max_walk_minutes:
            return "walking"
        return "transit"
    base = leg_mode(a, b, preferences.transport_mode)
    if base != "walking":
        return base
    threshold = {
        "longer_gaps": preferences.max_walk_minutes,
        "hot_tired": max(10, preferences.max_walk_minutes // 2),
        "time_saver": 8,
        "rarely": preferences.max_walk_minutes * 2,
    }[preferences.metro_preference]
    return preferences.transport_mode if walking > threshold else "walking"


def _neighborhood_radius(preferences: SightseeingPreferences):
    radius = {
        "one_area": 3,
        "few_areas": 8,
        "whole_city": 20,
    }[preferences.neighborhood_strategy]
    return {
        "clustered": min(radius, 3),
        "mixed": radius,
        "spread": max(radius, 12),
    }[preferences.walking_style]


def _cluster_centroid(options, indices):
    points = [options[index] for index in indices if options[index].get("latitude") is not None]
    if not points:
        return None
    return {
        "latitude": sum(point["latitude"] for point in points) / len(points),
        "longitude": sum(point["longitude"] for point in points) / len(points),
    }


def _cluster_candidates(options, chosen, required, capacities, preferences, passive_signals=None):
    """Assign selected candidates to day clusters before scheduling their hours."""

    pools = [[] for _ in capacities]
    if not chosen or not pools:
        return pools
    available_days = [index for index, (_, _, capacity, _, _) in enumerate(capacities) if capacity]
    if not available_days:
        return pools
    seeds = []
    for index in chosen:
        if index in required and len(seeds) < len(available_days):
            seeds.append(index)
    remaining = [index for index in chosen if index not in seeds]
    radius = _neighborhood_radius(preferences)
    passive_style = (passive_signals or {}).get("walking_style", {}).get("value")
    neighbor_counts = {
        index: sum(
            _distance(options[index], options[other]) <= radius
            for other in chosen
            if other != index
        )
        for index in chosen
    }
    while len(seeds) < len(available_days) and remaining:
        if not seeds:
            viable = [index for index in remaining if neighbor_counts[index] >= 1]
            pick = max(viable or remaining, key=lambda index: -chosen.index(index))
        else:
            viable = [index for index in remaining if neighbor_counts[index] >= 1]
            pick = max(
                viable or remaining,
                key=lambda index: (
                    min(_distance(options[index], options[seed]) for seed in seeds),
                    -chosen.index(index),
                ),
            )
        seeds.append(pick)
        remaining.remove(pick)
    for day_index, seed in zip(available_days, seeds, strict=False):
        pools[day_index].append(seed)

    for index in remaining:
        choices = []
        for day_index in available_days:
            capacity = capacities[day_index][2]
            centroid = _cluster_centroid(options, pools[day_index])
            distance = _distance(options[index], centroid) if centroid is not None else 0
            overflow = max(0, len(pools[day_index]) + 1 - capacity)
            radius_penalty = max(0, distance - radius)
            passive_penalty = (
                -distance
                if passive_style == "clustered"
                else distance
                if passive_style == "spread"
                else 0
            )
            choices.append(
                (
                    overflow,
                    radius_penalty,
                    passive_penalty,
                    distance,
                    len(pools[day_index]),
                    day_index,
                )
            )
        _, _, _, _, _, day_index = min(choices)
        pools[day_index].append(index)
    return pools


def _route_details(options, first_index, second_index, mode, route_matrix):
    approximate = travel_minutes(options[first_index], options[second_index], mode)
    if not route_matrix:
        return approximate, "estimated_" + mode, False
    route = route_matrix.get((first_index, second_index))
    if route is None:
        return approximate, "estimated_" + mode, False
    duration = getattr(route, "duration_minutes", None)
    source = getattr(route, "source", None) or "route_provider"
    verified = bool(getattr(route, "verified", False))
    if isinstance(route, dict):
        duration = route.get("duration_minutes")
        source = route.get("source") or source
        verified = bool(route.get("verified", False))
    if not isinstance(duration, (int, float)) or duration < 0:
        return approximate, "estimated_" + mode, False
    return math.ceil(duration), source if verified else "estimated_" + mode, verified


def _cluster_transfers(schedule):
    return [
        {
            "from_option_index": previous["option_index"],
            "to_option_index": current["option_index"],
            "minutes": current.get("travel_minutes"),
            "mode": current.get("travel_mode"),
            "source": current.get("travel_source"),
            "verified": bool(current.get("travel_verified", False)),
        }
        for previous, current in zip(schedule, schedule[1:])
    ]


def fit_meal(
    options,
    meals,
    schedule,
    day,
    fixed,
    timezone,
    preferences,
    slot,
    *,
    destination_leg_index=None,
    option_leg_indices=None,
    route_matrix=None,
):
    from vayca_agent.recommendation.intent import parse_recommendation_query

    _, dietary = parse_recommendation_query(preferences.food_preferences)
    _, busy, _ = _busy_windows(fixed, day, timezone, meal_slots=[slot])
    meal_window = _meal_window(slot)
    # Remove the synthetic meal window; scheduled attractions and commitments stay blocked.
    busy = [window for window in busy if window != meal_window]

    def minute(value):
        return int(value[11:13]) * 60 + int(value[14:16])

    choices = []
    for index in meals:
        option = options[index]
        if destination_leg_index is not None and option_leg_indices is not None:
            if option_leg_indices.get(index) != destination_leg_index:
                continue
        if not set(dietary.dietary_required).issubset(option.get("dietary_features", [])):
            continue
        distances = [_distance(option, options[stop["option_index"]]) for stop in schedule]
        if (
            preferences.meal_location_preference == "near_activities"
            and distances
            and min(distances) > 3
        ):
            continue
        protected = list(busy)
        for stop in schedule:
            stop_index = stop["option_index"]
            before_meal = minute(stop["starts_local"]) <= meal_window[0]
            first_index, second_index = (stop_index, index) if before_meal else (index, stop_index)
            mode = preferred_leg_mode(options[first_index], options[second_index], preferences)
            transfer, _, _ = _route_details(
                options,
                first_index,
                second_index,
                mode,
                route_matrix,
            )
            protected.append(
                (minute(stop["starts_local"]) - transfer, minute(stop["ends_local"]) + transfer)
            )
        fit = _fit_stop(
            option,
            day,
            meal_window[0],
            sorted(protected),
            latest=meal_window[1],
            day_start=0,
        )
        if fit:
            choices.append((min(distances, default=0), index, fit))
    if not choices:
        return None
    _, index, (start, duration, hours) = min(choices)
    return {
        "option_index": index,
        "starts_local": f"{day}T{start // 60:02d}:{start % 60:02d}",
        "ends_local": f"{day}T{(start + duration) // 60:02d}:{(start + duration) % 60:02d}",
        "visit_minutes": duration,
        "travel_minutes": None,
        "travel_source": "unknown_transfer",
        "travel_mode": preferences.transport_mode,
        "hours_status": hours,
        "meal": slot,
    }


def fit_lunch(options, meals, schedule, day, fixed, timezone, preferences):
    """Backward-compatible lunch helper for existing draft callers."""

    return fit_meal(options, meals, schedule, day, fixed, timezone, preferences, "lunch")


def build_day_draft(
    options,
    view,
    preferences: SightseeingPreferences,
    *,
    route_matrix=None,
    passive_signals=None,
):
    """Cluster unique verified places, then schedule each cluster around fixed plans."""
    days = trip_days(view)
    legs = _destination_legs(view, preferences)
    multi_destination = len(legs) > 1
    day_leg_indices = _leg_day_indices(days, len(legs)) if legs else [None for _ in days]
    trip_timezone = view["trip"].get("timezone")
    day_timezones = [
        _destination_timezone(
            legs[leg_index],
            fallback=trip_timezone if not multi_destination else None,
        )
        if leg_index is not None
        else trip_timezone
        for leg_index in day_leg_indices
    ]
    existing = [i for i in view["items"] if i["status"] != "cancelled"]
    capacities = []
    blocked_days = set()
    for day, leg_index, day_timezone in zip(days, day_leg_indices, day_timezones, strict=True):
        fixed, busy, warnings = _busy_windows(
            existing,
            day,
            day_timezone or trip_timezone,
            preferences.include_meals,
            preferences.meal_slots if preferences.include_meals else None,
        )
        if multi_destination and any(
            item.get("kind") not in {"hotel", "transit"}
            and (fixed_leg := _option_leg_index(item, legs)) is not None
            and fixed_leg != leg_index
            for item in fixed
        ):
            blocked_days.add(day)
            warnings.append(
                "An existing plan is in another route city. Adjust the route or dates "
                "before adding suggestions to this day."
            )
        if multi_destination and day_timezone is None:
            blocked_days.add(day)
            warnings.append(
                f"Local timezone for {legs[leg_index]} is unverified; "
                "stops stay open until it is confirmed."
            )
        occupied = sum(
            i.get("kind")
            not in (
                {"hotel", "transit", "dining"}
                if preferences.include_meals
                else {"hotel", "transit"}
            )
            for i in fixed
        )
        capacities.append(
            (
                day,
                fixed,
                0 if day in blocked_days else max(0, preferences.stops_per_day - occupied),
                busy,
                warnings,
            )
        )
    target = sum(capacity for _, _, capacity, _, _ in capacities)
    meal_target = 0
    known_titles = {i["title"].casefold().strip() for i in existing}
    candidates, meals, seen = [], [], set()
    option_leg_indices = {}
    for index, option in enumerate(options):
        if option["title"].casefold().strip() in known_titles:
            continue
        if option.get("latitude") is None or option.get("longitude") is None:
            continue
        destination = view["trip"].get("destination")
        leg_index = None
        if multi_destination:
            leg_index = _option_leg_index(
                option,
                legs,
                allow_day_trips=preferences.day_trip_preference == "include_day_trips",
            )
            if leg_index is None:
                continue
            option_leg_indices[index] = leg_index
        elif destination and not in_destination_or_day_trip(
            option,
            destination,
            allow_day_trips=preferences.day_trip_preference == "include_day_trips",
        ):
            continue
        identities = _option_identity_keys(option, leg_index)
        if seen.intersection(identities):
            continue
        seen.update(identities)
        (meals if option.get("kind") == "dining" else candidates).append(index)
    famous = [i for i in candidates if options[i].get("discovery_lane") == "famous"]
    local = [i for i in candidates if i not in famous]
    shopping = [i for i in candidates if options[i].get("search_interest") == "shopping"]
    famous_target = round(target * preferences.famous_share)
    required = {
        i
        for i in candidates
        if any(normalized(name) in normalized(options[i]["title"]) for name in preferences.must_see)
    }
    if multi_destination:
        leg_targets = [
            sum(capacities[index][2] for index, value in enumerate(day_leg_indices) if value == leg)
            for leg in range(len(legs))
        ]
        chosen = []
        for leg_index, leg_target in enumerate(leg_targets):
            leg_candidates = [
                index for index in candidates if option_leg_indices[index] == leg_index
            ]
            leg_famous = [
                index
                for index in leg_candidates
                if options[index].get("discovery_lane") == "famous"
            ]
            leg_local = [index for index in leg_candidates if index not in leg_famous]
            leg_shopping = [
                index
                for index in leg_candidates
                if options[index].get("search_interest") == "shopping"
            ]
            leg_required = [index for index in leg_candidates if index in required]
            leg_chosen = leg_shopping[: min(len(leg_shopping), leg_target)]
            leg_chosen += [index for index in leg_required if index not in leg_chosen]
            leg_famous_target = round(leg_target * preferences.famous_share)
            leg_chosen += [
                index
                for index in leg_famous[:leg_famous_target]
                + leg_local[: leg_target - leg_famous_target]
                if index not in leg_chosen
            ]
            leg_chosen = leg_chosen[: max(leg_target, len(leg_required))]
            leg_chosen += [index for index in leg_candidates if index not in leg_chosen][
                : max(0, leg_target - len(leg_chosen))
            ]
            chosen.extend(leg_chosen)
        if len(chosen) < target:
            chosen += [index for index in candidates if index not in chosen][: target - len(chosen)]
    else:
        chosen = shopping[: min(len(shopping), len(days))]
        chosen += [i for i in candidates if i in required and i not in chosen]
        chosen += [
            i for i in famous[:famous_target] + local[: target - famous_target] if i not in chosen
        ]
        chosen = chosen[: max(target, len(required))]
        chosen += [i for i in candidates if i not in chosen][: max(0, target - len(chosen))]
    reserves = [i for i in candidates if i not in chosen]
    cluster_pools = [[] for _ in capacities]
    if multi_destination:
        for leg_index in range(len(legs)):
            leg_days = [index for index, value in enumerate(day_leg_indices) if value == leg_index]
            if not leg_days:
                continue
            leg_pools = _cluster_candidates(
                options,
                [index for index in chosen if option_leg_indices[index] == leg_index],
                {index for index in required if option_leg_indices[index] == leg_index},
                [capacities[index] for index in leg_days],
                preferences,
                passive_signals,
            )
            for day_offset, day_index in enumerate(leg_days):
                cluster_pools[day_index] = leg_pools[day_offset]
    else:
        cluster_pools = _cluster_candidates(
            options, chosen, required, capacities, preferences, passive_signals
        )
    draft = []
    remaining_reserves = list(reserves)
    for day_index, (day, fixed, capacity, busy, warnings) in enumerate(capacities):
        day_leg_index = day_leg_indices[day_index]
        day_timezone = day_timezones[day_index]
        stops, schedule = [], []
        cursor = 540
        cluster_pool = list(cluster_pools[day_index])
        anchor_index = cluster_pool[0] if cluster_pool else None
        radius = _neighborhood_radius(preferences)
        spread_fallback = False
        while len(stops) < capacity:
            fits = []
            for ignore_radius in (False, True):
                fits = []
                for pool in (cluster_pool, remaining_reserves):
                    for index in pool:
                        option = options[index]
                        if index in stops:
                            continue
                        if multi_destination and option_leg_indices.get(index) != day_leg_index:
                            continue
                        option_is_day_trip = option.get("day_trip") is True
                        has_day_trip = any(options[j].get("day_trip") is True for j in stops)
                        if (option_is_day_trip and stops) or (
                            has_day_trip and not option_is_day_trip
                        ):
                            continue
                        if (
                            not ignore_radius
                            and stops
                            and anchor_index is not None
                            and _distance(options[anchor_index], option) > radius
                            and index not in required
                        ):
                            continue
                        mode = (
                            preferred_leg_mode(options[stops[-1]], option, preferences)
                            if stops
                            else preferences.transport_mode
                        )
                        travel = (
                            _route_details(options, stops[-1], index, mode, route_matrix)[0]
                            if stops
                            else 0
                        )
                        fit = _fit_stop(option, day, cursor + travel, busy)
                        if fit:
                            neighbors = sum(
                                _distance(option, options[j]) <= radius
                                for j in [*cluster_pool, *remaining_reserves]
                            )
                            fits.append(
                                (
                                    index not in required,
                                    fit[0],
                                    not stops and neighbors < capacity,
                                    travel,
                                    index,
                                    fit,
                                )
                            )
                    if fits:
                        break
                if fits:
                    spread_fallback = ignore_radius
                    break
            if not fits:
                break
            _, _, _, travel, index, (start, duration, hours) = min(fits)
            transfer_unknown = not stops or (
                bool(fixed) and any(cursor < upper and start >= lower for lower, upper in busy)
            )
            mode = (
                preferred_leg_mode(options[stops[-1]], options[index], preferences)
                if stops
                else preferences.transport_mode
            )
            stops.append(index)
            if index in cluster_pool:
                cluster_pool.remove(index)
            elif index in remaining_reserves:
                remaining_reserves.remove(index)
            cursor = start + duration
            route_minutes, route_source, route_verified = (
                _route_details(options, stops[-2], index, mode, route_matrix)
                if len(stops) > 1
                else (0, "unknown_transfer", False)
            )
            schedule.append(
                {
                    "option_index": index,
                    "starts_local": f"{day}T{start // 60:02d}:{start % 60:02d}",
                    "ends_local": f"{day}T{cursor // 60:02d}:{cursor % 60:02d}",
                    "visit_minutes": duration,
                    "travel_minutes": None if transfer_unknown else route_minutes,
                    "travel_source": "unknown_transfer" if transfer_unknown else route_source,
                    "travel_verified": False if transfer_unknown else route_verified,
                    "travel_mode": mode,
                    "hours_status": hours,
                    "timezone": day_timezone,
                }
            )
        open_activities = capacity - len(stops)
        requested_meals = (
            list(preferences.meal_slots)
            if preferences.include_meals
            and day not in blocked_days
            and not any(i.get("kind") == "dining" for i in fixed)
            and not any(options[index].get("day_trip") is True for index in stops)
            else []
        )
        meal_target += len(requested_meals)
        missing_meals = 0
        open_meals = []
        for meal_slot in requested_meals:
            meal = fit_meal(
                options,
                meals,
                schedule,
                day,
                fixed,
                day_timezone,
                preferences,
                meal_slot,
                destination_leg_index=day_leg_index if multi_destination else None,
                option_leg_indices=option_leg_indices if multi_destination else None,
                route_matrix=route_matrix,
            )
            if meal:
                meal["timezone"] = day_timezone
                schedule.append(meal)
                meals.remove(meal["option_index"])
                schedule.sort(key=lambda stop: stop["starts_local"])
                stops = [stop["option_index"] for stop in schedule]
                # fit_lunch checked these gaps; update the displayed legs.
                for position, stop in enumerate(schedule):
                    if position:
                        stop["travel_mode"] = preferred_leg_mode(
                            options[schedule[position - 1]["option_index"]],
                            options[stop["option_index"]],
                            preferences,
                        )
                        (
                            stop["travel_minutes"],
                            stop["travel_source"],
                            stop["travel_verified"],
                        ) = _route_details(
                            options,
                            schedule[position - 1]["option_index"],
                            stop["option_index"],
                            stop["travel_mode"],
                            route_matrix,
                        )
            else:
                missing_meals += 1
                open_meals.append(_open_meal_window(day, meal_slot))
                warnings.append(
                    f"{meal_slot.title()} left open: no sourced food option fits your "
                    "preferences and time."
                )
        if spread_fallback:
            warnings.append("Some stops are farther apart than your preferred daily cluster.")
        if any(s["hours_status"] == "unknown" for s in schedule):
            warnings.append("Opening hours are missing for some stops.")
        if anchor_index is None and stops:
            anchor_index = stops[0]
        cluster_distance = (
            max(
                (_distance(options[anchor_index], options[index]) for index in stops),
                default=0,
            )
            if anchor_index is not None
            else 0
        )
        has_required = any(index in required for index in stops)
        cluster_reason = (
            "must_see_constraint"
            if has_required and cluster_distance > radius
            else "walkability"
            if preferences.walking_style == "clustered"
            or preferences.neighborhood_strategy == "one_area"
            else "nearby_stops"
        )
        cluster_anchor = options[anchor_index]["title"] if anchor_index is not None else None
        open_transfer = None
        if multi_destination and day_index > 0 and day_leg_index != day_leg_indices[day_index - 1]:
            previous_leg = legs[day_leg_indices[day_index - 1]]
            current_leg = legs[day_leg_index]
            open_transfer = {
                "from_destination": previous_leg,
                "to_destination": current_leg,
                "from_date": days[day_index - 1],
                "to_date": day,
                "status": "open",
                "travel_minutes": None,
                "travel_source": "unverified",
                "verified": False,
                "note": "Intercity travel is open; add and verify the transfer before approval.",
            }
            warnings.append(
                f"Transfer from {previous_leg} to {current_leg} is open; "
                "intercity travel is not planned or verified."
            )
        draft.append(
            {
                "date": day,
                "timezone": day_timezone,
                "destination": legs[day_leg_index] if day_leg_index is not None else None,
                "destination_leg": legs[day_leg_index] if day_leg_index is not None else None,
                "destination_leg_index": day_leg_index,
                "option_indices": stops,
                "existing_item_ids": [i["id"] for i in fixed],
                "anchor_count": sum(options[i].get("kind") != "dining" for i in stops),
                "meal_count": sum(options[i].get("kind") == "dining" for i in stops),
                "requested_meal_slots": requested_meals,
                "open_meal_windows": open_meals,
                "unfilled_stops": open_activities + missing_meals,
                "schedule": schedule,
                "transfers": _cluster_transfers(schedule),
                "cluster_id": f"day-{day_index + 1}",
                "cluster_label": f"Near {cluster_anchor}" if cluster_anchor else "Nearby stops",
                "cluster_anchor": cluster_anchor,
                "cluster_reason": cluster_reason,
                "cluster_radius_km": round(cluster_distance, 2),
                "open_transfer": open_transfer,
                "warnings": warnings,
            }
        )
    selected = [i for day in draft for i in day["option_indices"]]
    base_notice = (
        "Provisional day plan with local timezones shown on each stop. "
        "Activities are separate from "
        "sourced meal stops; an unavailable meal remains an open window rather than an invented "
        "venue. "
        "Stops are clustered before timing; travel times are verified only when a bounded route "
        "check is available, otherwise they are estimates. "
        "Regular opening hours are checked when "
        "available. Confirm holiday hours, tickets and travel before booking. "
        "Existing plans are preserved."
    )
    if multi_destination:
        base_notice += (
            " Each day is assigned to one route leg in order. Intercity transfers are shown as "
            "open and have no estimated or verified travel time."
        )
    return {
        "days": draft,
        "destination_legs": list(legs) if multi_destination else [],
        "route_mode": "multi_destination" if multi_destination else "single_destination",
        "intercity_transfers": [day["open_transfer"] for day in draft if day.get("open_transfer")],
        "preferences": preferences.model_dump(),
        "interest_summary": ", ".join(
            {
                "culture": "culture & history",
                "food": "food & local life",
                "outdoors": "nature & views",
            }[interest]
            for interest in preferences.interests
        ),
        "unfulfilled_must_see": [
            name
            for name in preferences.must_see
            if not any(normalized(name) in normalized(options[i]["title"]) for i in selected)
            and not any(normalized(name) in normalized(item["title"]) for item in existing)
        ],
        "food_summary": preferences.food_preferences
        if preferences.include_meals
        else "Meals left open",
        "meal_slots": list(preferences.meal_slots) if preferences.include_meals else [],
        "meal_target": meal_target,
        "shopping_summary": preferences.shopping_interests or "No shopping goals",
        "transport_mode": preferences.transport_mode,
        "passive_signals": passive_signals or {},
        "target_count": target + meal_target,
        "planned_count": len(selected),
        "famous_count": sum(options[i].get("discovery_lane") == "famous" for i in selected),
        "notice": base_notice,
    }
