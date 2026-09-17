"""Product contract: repair dependencies without destroying the rest of the day."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.itinerary_replanning import (
    _affected_items,
    _build_option,
    parse_replan_request,
)

DAY = "2030-04-15"
NOW = datetime(2030, 4, 15, 13, tzinfo=UTC)
MESSAGE = "I'm exhausted. I don't want to walk much anymore, and I'm craving ramen tonight."


def agenda():
    specifications = [
        ("breakfast", "Breakfast", "dining", "09:00", "09:45", 5, "completed"),
        ("museum", "Museum", "activity", "10:00", "12:00", 5, "completed"),
        ("lunch", "Lunch", "dining", "12:30", "13:30", 5, "planned"),
        ("neighborhood", "Neighborhood exploration", "activity", "14:00", "15:30", 40, "planned"),
        ("viewpoint", "Viewpoint", "activity", "17:00", "18:00", 35, "planned"),
        ("dinner", "Dinner", "dining", "19:30", "20:30", 5, "planned"),
    ]
    return {
        "trip": {"starts_on": DAY, "ends_on": DAY, "timezone": "UTC", "destination": "Paris"},
        "items": [
            {
                "id": ident,
                "title": title,
                "kind": kind,
                "status": status,
                "editable": True,
                "starts_local": f"{DAY}T{start}",
                "ends_local": f"{DAY}T{end}",
                "starts_at": f"{DAY}T{start}:00+00:00",
                "ends_at": f"{DAY}T{end}:00+00:00",
                "travel_mode": "walking",
                "travel_minutes": walking,
                "walking_minutes": walking,
                "latitude": 48.8566,
                "longitude": 2.3522,
                "timezone": "UTC",
            }
            for ident, title, kind, start, end, walking, status in specifications
        ],
    }


def test_exact_canonical_request_targets_only_future_walking_and_dinner():
    view = agenda()
    before = deepcopy(view)
    intent = parse_replan_request(MESSAGE)
    assert intent is not None
    affected, preserved = _affected_items(view, DAY, intent, NOW)
    assert {item["id"] for item in affected} == {"neighborhood", "viewpoint", "dinner"}
    assert {item["id"] for item in preserved} == {"breakfast", "museum", "lunch"}
    assert view == before


def test_fixed_dinner_survives_cuisine_request_and_low_walk_cafe_is_unaffected():
    view = agenda()
    view["items"][-1]["status"] = "booked"
    view["items"][3].update(title="Quiet cafe", walking_minutes=5, travel_minutes=5)
    intent = parse_replan_request(MESSAGE)
    assert intent is not None
    affected, preserved = _affected_items(view, DAY, intent, NOW)
    assert {item["id"] for item in affected} == {"viewpoint"}
    assert {item["id"] for item in preserved} == {
        "breakfast",
        "museum",
        "lunch",
        "neighborhood",
        "dinner",
    }


def test_afternoon_is_a_scope_not_permission_to_replace_valid_activities():
    view = agenda()
    view["items"][3].update(title="Quiet cafe", walking_minutes=5, travel_minutes=5)
    intent = parse_replan_request("I'm tired. Less walking this afternoon, please.")
    assert intent is not None
    affected, _ = _affected_items(view, DAY, intent, NOW)
    assert {item["id"] for item in affected} == {"viewpoint"}


@pytest.mark.parametrize("message", ["I'm not tired.", "I don't want ramen tonight."])
def test_negation_does_not_invent_positive_request(message):
    intent = parse_replan_request(message)
    if intent is not None:
        assert not intent.tired
        assert not getattr(intent, "target_terms", [])


@pytest.mark.parametrize(
    "message",
    [
        "I want ramen tonight. Replan dinner.",
        "I'm tired. Make this afternoon easier, and I want ramen for dinner.",
    ],
)
def test_sourced_ramen_repair_preserves_in_progress_lunch_and_respects_dinner_hours(message):
    view = agenda()
    # Isolate the dinner dependency; the walking-heavy activities become short transfers.
    for item in view["items"]:
        item.update(walking_minutes=5, travel_minutes=5)
    intent = parse_replan_request(message)
    assert intent is not None
    affected, preserved = _affected_items(view, DAY, intent, NOW)
    assert {item["id"] for item in affected} == {"dinner"}
    options = [
        {
            "title": "Sourced ramen",
            "kind": "dining",
            "location": "Paris",
            "latitude": 48.8566,
            "longitude": 2.3522,
            "categories": ["restaurant"],
            "cuisines": ["ramen"],
            "source_url": "https://example.com/ramen",
            "verification_level": "checked",
            "visit_minutes": 60,
            "regular_opening_hours": {
                "periods": [
                    {
                        "open": {"day": 1, "hour": 19},
                        "close": {"day": 1, "hour": 22},
                    }
                ]
            },
        }
    ]
    draft = {
        "draft_id": "synthetic",
        "version": 1,
        "options": options,
        "itinerary": {
            "preferences": SightseeingPreferences(
                famous_share=0,
                stops_per_day=3,
                food_preferences="ramen",
                meal_slots=["dinner"],
            ).model_dump()
        },
    }
    proposal = _build_option(
        options, view, preserved, affected, DAY, draft, intent, "nearby", "synthetic-proposal", NOW
    )
    assert proposal is not None
    assert proposal["changes"]["removed"] == ["Dinner"]
    assert len(proposal["plans"]) == 1
    dinner = proposal["plans"][0]
    assert dinner["kind"] == "dining" and "ramen" in dinner["title"].lower()
    assert f"{DAY}T19:00" <= dinner["starts_local"] < f"{DAY}T22:00"
    assert dinner["provenance"]["hours_status"] == "regular_hours"
    assert set(proposal["changes"]["preserved"]) == {
        "Breakfast",
        "Museum",
        "Lunch",
        "Neighborhood exploration",
        "Viewpoint",
    }


def test_long_transit_is_not_misread_as_long_walking():
    view = agenda()
    cafe = view["items"][3]
    cafe.update(title="Quiet cafe", travel_mode="transit", travel_minutes=40)
    cafe.pop("walking_minutes")
    intent = parse_replan_request("I'm tired. Less walking this afternoon, please.")
    assert intent is not None
    affected, _ = _affected_items(view, DAY, intent, NOW)
    assert {item["id"] for item in affected} == {"viewpoint"}


@pytest.mark.parametrize(
    "message",
    [
        "I'm tired. Make this evening easier.",
        "Make this evening cheaper.",
        "I'm running late. Replan this evening.",
    ],
)
def test_explicit_evening_scope_preserves_earlier_future_items(message):
    view = agenda()
    intent = parse_replan_request(message)
    assert intent is not None
    affected, _ = _affected_items(view, DAY, intent, NOW)
    assert "neighborhood" not in {item["id"] for item in affected}


def test_generic_wants_do_not_hijack_trip_creation_or_recommendation():
    from vayca_agent.services.itinerary_replanning import is_replan_request

    assert not is_replan_request("I want to plan a trip to Paris in October")
    assert not is_replan_request("I want ramen")
    assert is_replan_request("I want ramen tonight")


def test_afternoon_walking_and_dinner_cuisine_have_separate_scopes():
    view = agenda()
    view["items"][1].update(status="planned", walking_minutes=45, title="Morning walking tour")
    intent = parse_replan_request(
        "I'm tired. Make this afternoon easier, and I want ramen for dinner."
    )
    assert intent is not None
    affected, _ = _affected_items(view, DAY, intent, datetime(2030, 4, 15, 8, tzinfo=UTC))
    assert {item["id"] for item in affected} == {"neighborhood", "viewpoint", "dinner"}


@pytest.mark.parametrize(
    "message", ["I'm not exhausted", "I am not running late", "I want to book dinner tonight"]
)
def test_classifier_and_parser_reject_negated_or_booking_food_changes(message):
    from vayca_agent.services.itinerary_replanning import is_replan_request

    assert not is_replan_request(message)
    assert parse_replan_request(message) is None


@pytest.mark.parametrize(
    "message,expected",
    [
        ("I want sushi at dinner", {"dinner"}),
        ("I want sushi around lunch", {"lunch"}),
        ("I want ramen at 13h", {"lunch"}),
    ],
)
def test_contextual_meal_forms_select_one_meal(message, expected):
    from vayca_agent.services.itinerary_replanning import is_replan_request

    assert is_replan_request(message)
    intent = parse_replan_request(message)
    assert intent is not None
    affected, _ = _affected_items(agenda(), DAY, intent, datetime(2030, 4, 15, 8, tzinfo=UTC))
    assert {item["id"] for item in affected} == expected


@pytest.mark.parametrize(
    "message",
    [
        "I am not really exhausted.",
        "I don't think I'm tired.",
        "I don't want to replan this",
        "No need to replan",
    ],
)
def test_clause_negation_does_not_create_a_state_change(message):
    from vayca_agent.services.itinerary_replanning import is_replan_request

    assert not is_replan_request(message)
    assert parse_replan_request(message) is None


def test_positive_clause_and_explicit_replan_day_remain_authoritative():
    intent = parse_replan_request(
        "I'm not hungry, but I'm exhausted. Replan tomorrow. The museum is closed today."
    )
    assert intent is not None and intent.tired and intent.day_hint == "tomorrow"
