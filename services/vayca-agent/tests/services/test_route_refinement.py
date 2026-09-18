from types import SimpleNamespace

import pytest

from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.recommendations import _route_refined_draft
from vayca_agent.services.sightseeing import build_day_draft


def _view():
    return {
        "trip": {
            "destination": "Paris",
            "starts_on": "2026-10-01",
            "ends_on": "2026-10-01",
        },
        "items": [],
    }


def _options():
    return [
        {
            "title": f"Stop {index}",
            "place_id": str(index),
            "source_url": f"https://example.com/{index}",
            "latitude": 48.85 + index * 0.001,
            "longitude": 2.30,
            "location": f"{index} Rue Paris, Paris",
        }
        for index in range(4)
    ]


def test_verified_long_route_keeps_meal_after_arrival_window():
    options = [
        {
            "title": "Museum",
            "place_id": "museum",
            "source_url": "https://example.com/museum",
            "latitude": 48.850,
            "longitude": 2.300,
            "location": "Museum, Paris",
            "categories": ["museum"],
            "discovery_lane": "famous",
        },
        {
            "title": "Lunch",
            "place_id": "lunch",
            "source_url": "https://example.com/lunch",
            "latitude": 48.860,
            "longitude": 2.310,
            "location": "Lunch, Paris",
            "kind": "dining",
            "dietary_features": [],
        },
    ]
    preferences = SightseeingPreferences(
        famous_share=1,
        stops_per_day=1,
        interests=["culture"],
        food_preferences="local food",
        meal_slots=["lunch"],
    )
    draft = build_day_draft(options, _view(), preferences)
    activity, meal = draft["days"][0]["schedule"]
    assert activity["ends_local"] == "2026-10-01T11:00"
    assert meal["starts_local"] == "2026-10-01T12:00"

    refined = build_day_draft(
        options,
        _view(),
        preferences,
        route_matrix={
            (0, 1): SimpleNamespace(
                duration_minutes=180,
                source="google_routes",
                verified=True,
            )
        },
    )
    schedule = refined["days"][0]["schedule"]
    activity = schedule[0]
    assert activity["ends_local"] == "2026-10-01T11:00"
    scheduled_meals = [stop for stop in schedule if stop.get("meal") == "lunch"]
    assert not scheduled_meals or scheduled_meals[0]["starts_local"] >= "2026-10-01T14:00"
    assert refined["days"][0]["open_meal_windows"] or scheduled_meals


@pytest.mark.asyncio
async def test_route_refinement_caps_verified_calls_and_labels_estimates():
    class Provider:
        verified = True

        def __init__(self):
            self.calls = []

        async def route(self, origin, destination, *, travel_mode):
            self.calls.append((origin, destination, travel_mode))
            return SimpleNamespace(
                duration_minutes=33,
                source="google_routes",
                verified=True,
            )

    options = _options()
    view = _view()
    preferences = SightseeingPreferences(famous_share=1, stops_per_day=3)
    draft = build_day_draft(options, view, preferences)
    provider = Provider()
    refined, telemetry = await _route_refined_draft(
        SimpleNamespace(routing_provider=provider),
        options,
        view,
        preferences,
        draft,
        budget=1,
    )
    assert len(provider.calls) == 1
    assert telemetry == {"calls": 1, "failures": 0, "verified_legs": 1}
    assert refined["days"][0]["option_indices"] == [0, 2, 1]
    assert all(
        stop["travel_source"] == "estimated_walking" for stop in refined["days"][0]["schedule"][1:]
    )
