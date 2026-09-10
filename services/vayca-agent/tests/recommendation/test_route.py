import pytest

from vayca_agent.domain.providers import RouteEstimate as ProviderRouteEstimate
from vayca_agent.recommendation import (
    DetourPreference,
    MapsRoutingAdapter,
    Place,
    PlaceRouteEstimate,
    RecommendationRequest,
    StaticPlaceProvider,
    TripContext,
    annotate_route_context,
    default_engine,
    default_pack_loader,
    itinerary_fit_score,
    route_fit_score,
)


class FixtureMaps:
    name = "fixture-maps"

    async def route(self, origin, destination, *, departure_at=None):
        del departure_at
        minutes = {
            ("start", "end"): 30,
            ("start", "Cafe"): 12,
            ("Cafe", "end"): 22,
        }[(origin, destination)]
        return ProviderRouteEstimate(
            origin=origin,
            destination=destination,
            duration_minutes=minutes,
            distance_km=1,
            source=self.name,
        )


def test_route_context_uses_incremental_detour_not_straight_line_distance():
    place = Place(
        id="cafe",
        provider="static",
        entity_type="restaurant",
        name="Cafe",
        metadata={"expected_duration_minutes": 20},
    )
    request = RecommendationRequest(
        entity_type="restaurant",
        query="coffee on the way",
        context=TripContext(
            detour_preference=DetourPreference.MINIMIZE_DETOURS,
            available_minutes=45,
        ),
    )
    annotated = annotate_route_context(
        [place],
        [
            PlaceRouteEstimate(
                place_id="cafe",
                baseline_minutes=30,
                with_place_minutes=34,
                detour_minutes=4,
                route_fit_score=0.9,
            )
        ],
    )[0]

    assert route_fit_score(request, annotated) == 0.9
    assert itinerary_fit_score(request, annotated) == 1.0


def test_existing_maps_provider_can_supply_incremental_route_facts():
    import asyncio

    cafe = Place(
        id="cafe",
        provider="static",
        entity_type="restaurant",
        name="Cafe",
        address="Cafe",
    )

    async def run():
        adapter = MapsRoutingAdapter(FixtureMaps())
        estimate = await adapter.route_via("start", cafe, "end", travel_mode="walking")
        return estimate

    estimate = asyncio.run(run())
    assert estimate.with_place_minutes == 34
    assert estimate.place_id == "cafe"


def test_maps_adapter_preserves_mode_and_marks_fixture_time_unverified():
    import asyncio

    async def run():
        return await MapsRoutingAdapter(FixtureMaps()).route("start", "end", travel_mode="driving")

    estimate = asyncio.run(run())
    assert estimate.travel_mode == "driving"
    assert estimate.source == "fixture-maps"
    assert estimate.verified is False


def test_engine_uses_route_provider_metadata_for_ranked_candidate():
    import asyncio

    cafe = Place(
        id="cafe",
        provider="static",
        entity_type="restaurant",
        name="Cafe",
        address="Cafe",
        rating=4.7,
        review_count=500,
        categories=["restaurant"],
    )
    request = RecommendationRequest(
        entity_type="restaurant",
        query="coffee on the way",
        context=TripContext(
            route_origin="start",
            route_destination="end",
            detour_preference=DetourPreference.MINIMIZE_DETOURS,
        ),
    )

    async def run():
        return await default_engine().recommend(
            StaticPlaceProvider([cafe]),
            request,
            default_pack_loader().load("restaurants"),
            routing_provider=MapsRoutingAdapter(FixtureMaps()),
        )

    result = asyncio.run(run())
    assert result.results[0].detour_minutes == 4
    assert result.results[0].route_fit_score == pytest.approx(0.2)
    assert result.provider_calls == 4
    assert result.ranking_profile == "along_route"


def test_itinerary_window_rejects_a_stop_that_would_miss_the_next_commitment():
    import asyncio

    cafe = Place(
        id="slow-cafe",
        provider="static",
        entity_type="restaurant",
        name="Slow Cafe",
        rating=4.7,
        review_count=500,
        categories=["restaurant"],
        metadata={"expected_duration_minutes": 90},
    )
    request = RecommendationRequest(
        entity_type="restaurant",
        query="quick lunch",
        context=TripContext(available_minutes=45),
    )

    async def run():
        return await default_engine().recommend(
            StaticPlaceProvider([cafe]),
            request,
            default_pack_loader().load("restaurants"),
        )

    result = asyncio.run(run())
    assert result.results == []
    assert result.filter_reasons["itinerary_window"] == 1
