import pytest

from vayca_agent.domain.providers import RouteEstimate as ProviderRouteEstimate
from vayca_agent.recommendation import (
    DetourPreference,
    MapsRoutingAdapter,
    Place,
    PlaceRouteEstimate,
    RecommendationCandidate,
    RecommendationConstraints,
    RecommendationRequest,
    RouteEstimate,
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

    assert "travel_minutes" not in annotated.metadata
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


class CappedRouteFixture:
    name = "capped-route"
    verified = True

    async def route(self, origin, destination, *, travel_mode):
        minutes = {"Feasible": 20, "Over cap": 21}[destination]
        return RouteEstimate(
            origin=origin,
            destination=destination,
            travel_mode=travel_mode,
            duration_minutes=minutes,
            distance_km=2,
            source="capped-route",
            verified=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("pack_id", ["general", "restaurants"])
@pytest.mark.parametrize("origin_field", ["route_origin", "current_location"])
async def test_max_travel_filters_actual_route_annotation_before_ranking(pack_id, origin_field):
    places = [
        Place(
            id="over-cap",
            provider="static",
            entity_type="restaurant",
            name="Over cap",
            address="Over cap",
            categories=["restaurant"],
            rating=5.0,
            review_count=10_000,
        ),
        Place(
            id="feasible",
            provider="static",
            entity_type="restaurant",
            name="Feasible",
            address="Feasible",
            categories=["restaurant"],
            rating=4.5,
            review_count=500,
        ),
    ]
    request = RecommendationRequest(
        entity_type="restaurant",
        query="dinner within 20 minutes",
        constraints=RecommendationConstraints(max_travel_minutes=20),
        context=TripContext(**{origin_field: "start"}),
        limit=1,
    )

    result = await default_engine().recommend(
        StaticPlaceProvider(places),
        request,
        default_pack_loader().load(pack_id),
        routing_provider=CappedRouteFixture(),
    )

    assert [item.place.name for item in result.results] == ["Feasible"]
    assert result.filter_reasons == {"max_travel_minutes": 1}
    assert result.provider_calls == 3  # One search plus two bounded direct routes.
    over_cap = next(item for item in result.candidate_evaluations if item.place.name == "Over cap")
    assert over_cap.place.metadata["travel_minutes"] == 21
    assert over_cap.place.metadata["travel_time_verified"] is True
    assert over_cap.place.metadata["travel_time_source"] == "capped-route"
    assert over_cap.filter_reason == "max_travel_minutes"


@pytest.mark.parametrize("travel_minutes", [None, True, "20", float("nan"), float("inf"), -1])
def test_max_travel_rejects_unknown_or_invalid_metadata(travel_minutes):
    place = Place(
        id="unknown",
        provider="static",
        entity_type="restaurant",
        name="Unknown",
        rating=4.8,
        review_count=500,
        metadata={"travel_minutes": travel_minutes},
    )
    result = default_engine().rank(
        RecommendationRequest(
            entity_type="restaurant",
            query="dinner",
            constraints=RecommendationConstraints(max_travel_minutes=20),
        ),
        [RecommendationCandidate(place=place, retrieval_position=1)],
        default_pack_loader().load("restaurants"),
    )

    assert result.results == []
    assert result.filter_reasons == {"travel_time_unverified": 1}


@pytest.mark.parametrize("pack_id", ["general", "restaurants"])
@pytest.mark.parametrize(
    ("maximum", "travel_minutes", "travel_time_verified"),
    [(0, 0, True), (None, "not measured", False)],
)
def test_zero_boundary_and_no_cap_behavior(pack_id, maximum, travel_minutes, travel_time_verified):
    place = Place(
        id="boundary",
        provider="static",
        entity_type="restaurant",
        name="Boundary",
        rating=4.8,
        review_count=500,
        metadata={
            "travel_minutes": travel_minutes,
            "travel_time_verified": travel_time_verified,
        },
    )
    result = default_engine().rank(
        RecommendationRequest(
            entity_type="restaurant",
            query="dinner",
            constraints=RecommendationConstraints(max_travel_minutes=maximum),
        ),
        [RecommendationCandidate(place=place, retrieval_position=1)],
        default_pack_loader().load(pack_id),
    )

    assert bool(result.results) is True


@pytest.mark.parametrize(
    "metadata",
    [{"travel_minutes": 20}, {"travel_minutes": 20, "travel_time_verified": False}],
)
def test_max_travel_rejects_missing_or_false_route_verification(metadata):
    place = Place(
        id="unverified",
        provider="static",
        entity_type="restaurant",
        name="Unverified",
        rating=4.8,
        review_count=500,
        metadata=metadata,
    )
    result = default_engine().rank(
        RecommendationRequest(
            entity_type="restaurant",
            query="dinner",
            constraints=RecommendationConstraints(max_travel_minutes=20),
        ),
        [RecommendationCandidate(place=place, retrieval_position=1)],
        default_pack_loader().load("restaurants"),
    )

    assert result.results == []
    assert result.filter_reasons == {"travel_time_unverified": 1}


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
