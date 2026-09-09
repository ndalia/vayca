import json
from pathlib import Path
from uuid import uuid4

import pytest
from evals.recommendation_metrics import route_metrics

from vayca_agent.recommendation import (
    DetourPreference,
    LocationIntent,
    Place,
    PlaceRouteEstimate,
    RecommendationRequest,
    RouteEstimate,
    StaticPlaceProvider,
    TripContext,
    default_engine,
    default_pack_loader,
)

CASES = json.loads(
    (
        Path(__file__).resolve().parents[2] / "evals" / "recommendation_route_golden.json"
    ).read_text()
)


class RouteFixture:
    async def route(self, origin, destination, *, travel_mode):
        del travel_mode
        return RouteEstimate(
            origin=origin,
            destination=destination,
            duration_minutes=30,
            distance_km=2,
        )

    async def route_via(self, origin, place, destination, *, travel_mode):
        del origin, destination, travel_mode
        detour = 4 if place.name == "On route" else 40
        return PlaceRouteEstimate(place_id=place.id, with_place_minutes=30 + detour)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["case_id"])
async def test_route_golden_case(case):
    place = Place(
        id="on-route",
        provider="static",
        entity_type="restaurant",
        name="On route",
        address="Cafe",
        categories=["restaurant"],
        rating=4.7,
        review_count=500,
        metadata={"expected_duration_minutes": 30},
    )
    request = RecommendationRequest(
        request_id=uuid4(),
        entity_type="restaurant",
        query=case["query"],
        context=TripContext(
            location_intent=LocationIntent(case["location_intent"]),
            detour_preference=DetourPreference(case["detour_preference"]),
            route_origin="start",
            route_destination="end",
            available_minutes=case["available_minutes"],
        ),
        limit=3,
    )
    result = await default_engine().recommend(
        StaticPlaceProvider([place]),
        request,
        default_pack_loader().load("restaurants"),
        routing_provider=RouteFixture(),
    )

    assert result.ranking_profile == case["expected"]["route_profile"]
    assert route_metrics(result)["time_window_violation_rate"] == 0
    assert result.results[0].detour_minutes <= case["expected"].get("max_detour_minutes", 100)
