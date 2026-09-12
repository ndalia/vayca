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
