import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from vayca_agent.domain.providers import SearchResult
from vayca_agent.recommendation import (
    CachedPlaceProvider,
    GooglePlacesProvider,
    GoogleRoutesProvider,
    OvertureGooglePlaceProvider,
    OverturePlaceProvider,
    Place,
    RecommendationCandidate,
    RecommendationConstraints,
    RecommendationIntent,
    RecommendationPackLoader,
    RecommendationRequest,
    SearchProviderPlaceAdapter,
    StaticPlaceProvider,
    TripContext,
    default_engine,
    default_pack_loader,
    evidence_expires_at,
    next_question,
)
from vayca_agent.recommendation.engine import _filter_dietary
from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.recommendations import (
    Option,
    _compiled_constraint_text,
    _compiled_dietary_constraints,
    _compiled_fact_text,
    _compiled_preference_text,
    _recommendation_pack,
    _trip_recommendation_context,
    rank_verified_options,
)


def test_default_packs_validate_and_questions_are_configured():
    loader = default_pack_loader()
    assert loader.validate_all() == ("general", "restaurants")
    question = next_question(loader.load("restaurants"), {"cuisine": 0.1, "dietary": 0.1})
    assert question is not None and question.id == "cuisine"


def test_pack_selection_uses_words_not_substrings():
    assert _recommendation_pack("What should we do in Seattle?").id == "general"
    assert _recommendation_pack("Where should we eat in Seattle?").id == "restaurants"


def test_compiled_hard_constraints_stay_structured_and_dollar_budget_is_unverified():
    hard_dietary = SimpleNamespace(kind="dietary", value={"text": "vegan"})
    hard_budget = SimpleNamespace(kind="budget", value={"amount": 75, "currency": "USD"})
    soft_cuisine = SimpleNamespace(kind="cuisine", value={"text": "local"})
    compiled = SimpleNamespace(
        hard_constraints=[hard_dietary, hard_budget],
        soft_preferences=[soft_cuisine],
    )

    assert _compiled_preference_text(compiled) == ["local"]
    assert _compiled_constraint_text(compiled) == ["vegan"]
    assert _compiled_fact_text(hard_budget) == "budget: 75 USD"


def test_compiled_unrecognized_dietary_fact_is_not_dropped_by_query_parser():
    compiled = SimpleNamespace(
        hard_constraints=[
            SimpleNamespace(kind="dietary", value={"text": "Peanut allergy"}),
        ],
        soft_preferences=[],
    )

    assert _compiled_dietary_constraints(compiled) == ["peanut allergy"]


@pytest.mark.parametrize("query", ["ice cream", "coffee", "dessert", "sushi"])
def test_food_queries_use_restaurant_pack(query):
    assert _recommendation_pack(f"Find {query} in Seattle").id == "restaurants"


def test_trip_context_carries_ephemeral_execution_and_replan_state():
    now = datetime(2026, 9, 9, 12, tzinfo=UTC)
    fixed_id = uuid4()
    context = _trip_recommendation_context(
        {
            "trip": {"destination": "Seattle"},
            "items": [
                {
                    "id": str(uuid4()),
                    "starts_at": "2026-09-09T10:00:00+00:00",
                    "status": "planned",
                    "location": "Museum",
                    "kind": "activity",
                },
                {
                    "id": str(fixed_id),
                    "starts_at": "2026-09-09T14:00:00+00:00",
                    "status": "planned",
                    "location": "Dinner",
                    "kind": "dining",
                },
            ],
        },
        "I'm tired, skip shopping and find dinner earlier with less walking",
        preference_text="Keep it on route — less backtracking and walking.",
        received_at=now,
    )

    assert context.execution is not None
    assert context.execution.current_location == "Museum"
    assert context.execution.user_state == "tired"
    assert context.replan is not None
    assert context.replan.fixed_commitment_ids == [fixed_id]
    assert context.detour_preference.value == "MINIMIZE_DETOURS"


def test_verified_options_receive_pack_and_feature_metadata():
    option = Option(
        title="Cafe",
        kind="dining",
        location="Seattle",
        reason="Italian dinner",
        source_url="https://example.com/cafe",
        source_title="Cafe",
        rating=4.5,
        review_count=500,
        cuisines=["Italian"],
    )
    ranked, result = rank_verified_options(
        [option.model_dump()],
        query="Italian dinner",
        destination="Seattle",
        trip_id=uuid4(),
        user_id=uuid4(),
    )
    assert result.pack_id == "restaurants"
    assert ranked[0]["ranking"]["ranking_version"] == "weighted-v1"
    assert ranked[0]["score"] > 0


def test_invalid_pack_reference_fails_closed(tmp_path: Path):
    pack = tmp_path / "bad"
    pack.mkdir()
    (pack / "pack.json").write_text(
        '{"id":"bad","version":1,"entity_type":"restaurant",'
        '"files":{"intent":"intent.md","filters":"filters.json",'
        '"features":"features.json","ranking":"ranking.json"},'
        '"pipeline":{"filters":["not_registered"],"features":["quality"],'
        '"ranker":"weighted_v1"}}'
    )
    for name, contents in {
        "intent.md": "prompt",
        "filters.json": '{"names":["not_registered"]}',
        "features.json": '{"names":["quality"]}',
        "ranking.json": '{"version":"v1","weights":{"quality":1}}',
    }.items():
        (pack / name).write_text(contents)
    with pytest.raises(ValueError, match="unknown recommendation filter"):
        RecommendationPackLoader(tmp_path).load("bad")


@pytest.mark.asyncio
async def test_engine_filters_and_ranks_with_explanations():
    trip_id = uuid4()
    request = RecommendationRequest(
        user_id=uuid4(),
        entity_type="restaurant",
        query="vegan Italian dinner",
        intent=RecommendationIntent(raw_query="vegan Italian dinner"),
        constraints=RecommendationConstraints(dietary_required=["vegan"], price_max=3),
        context=TripContext(trip_id=trip_id, destination="Seattle"),
        limit=2,
    )
    places = [
        Place(
            id="good",
            provider="static",
            provider_id="good",
            entity_type="restaurant",
            name="Vegan Italian Kitchen",
            cuisines=["Italian"],
            dietary_features=["vegan"],
            price_level=2,
            rating=4.8,
            review_count=500,
        ),
        Place(
            id="filtered",
            provider="static",
            provider_id="filtered",
            entity_type="restaurant",
            name="Steak House",
            price_level=4,
            rating=5,
        ),
    ]
    result = await default_engine().recommend(
        StaticPlaceProvider(places), request, default_pack_loader().load("restaurants")
    )
    assert [item.place.id for item in result.results] == ["good"]
    assert result.filtered_count == 1
    assert result.filter_reasons == {"dietary_required": 1}
    assert len(result.candidate_evaluations) == 2
    assert result.candidate_evaluations[1].passed_filters is False
    assert result.results[0].contributions
    assert result.results[0].reasons


@pytest.mark.asyncio
async def test_sightseeing_ranking_preserves_activities_when_meals_are_plentiful():
    preferences = SightseeingPreferences(
        famous_share=0.5, stops_per_day=3, food_preferences="local food"
    )
    places = [
        Place(
            id=f"meal-{index}",
            provider="static",
            provider_id=f"meal-{index}",
            entity_type="restaurant",
            name=f"Lunch Cafe {index}",
            categories=["restaurant"],
            rating=4.8,
            review_count=500,
        )
        for index in range(12)
    ] + [
        Place(
            id=f"activity-{index}",
            provider="static",
            provider_id=f"activity-{index}",
            entity_type="activity",
            name=f"Museum {index}",
            categories=["museum"],
            rating=4.8,
            review_count=500,
        )
        for index in range(12)
    ]
    result = await default_engine().recommend(
        StaticPlaceProvider(places),
        RecommendationRequest(
            entity_type="any",
            query="Plan Paris",
            context=TripContext(destination="Paris"),
            limit=8,
            sightseeing=preferences,
        ),
        default_pack_loader().load("general"),
    )
    assert len(result.results) == 8
    assert sum(item.place.entity_type == "restaurant" for item in result.results) <= 2
    assert sum(item.place.entity_type == "activity" for item in result.results) >= 6


def test_strict_vegetarian_scope_requires_pure_restaurant_evidence():
    request = RecommendationRequest(
        entity_type="any",
        query="Plan a vegetarian trip",
        context=TripContext(destination="Paris"),
        sightseeing=SightseeingPreferences(
            famous_share=0.5,
            stops_per_day=3,
            food_preferences="vegetarian",
            vegetarian_scope="strict",
        ),
    )
    candidates = [
        RecommendationCandidate(
            place=Place(
                id="mixed",
                provider="static",
                provider_id="mixed",
                entity_type="restaurant",
                name="Mixed restaurant",
                dietary_features=["vegetarian"],
                metadata={"strict_vegetarian": False},
            ),
            retrieval_position=1,
        ),
        RecommendationCandidate(
            place=Place(
                id="pure",
                provider="static",
                provider_id="pure",
                entity_type="restaurant",
                name="Pure vegetarian restaurant",
                dietary_features=["vegetarian"],
                metadata={"strict_vegetarian": True},
            ),
            retrieval_position=2,
        ),
    ]
    assert _filter_dietary(request, candidates[0]).reason == "strict_vegetarian_required"
    assert _filter_dietary(request, candidates[1]).passed


def test_sightseeing_dietary_filter_unions_request_and_food_constraints():
    request = RecommendationRequest(
        entity_type="any",
        query="Plan a vegetarian trip",
        constraints=RecommendationConstraints(dietary_required=["vegan"]),
        context=TripContext(destination="Paris"),
        sightseeing=SightseeingPreferences(
            famous_share=0.5,
            stops_per_day=3,
            food_preferences="vegetarian",
        ),
    )
    both = RecommendationCandidate(
        place=Place(
            id="both",
            provider="static",
            provider_id="both",
            entity_type="restaurant",
            name="Both",
            dietary_features=["vegan", "vegetarian"],
        ),
        retrieval_position=1,
    )
    only_vegan = RecommendationCandidate(
        place=Place(
            id="vegan",
            provider="static",
            provider_id="vegan",
            entity_type="restaurant",
            name="Vegan",
            dietary_features=["vegan"],
        ),
        retrieval_position=2,
    )

    assert _filter_dietary(request, both).passed
    assert _filter_dietary(request, only_vegan).reason == "dietary_required"


@pytest.mark.asyncio
async def test_search_provider_adapter_normalizes_metadata():
    class Search:
        async def search(self, query, *, limit):
            assert "Seattle" in query and limit == 4
            return [
                SearchResult(
                    title="Cafe",
                    url="https://example.com/cafe",
                    snippet="Coffee",
                    metadata={"rating": 4.5, "categories": ["cafe"]},
                )
            ]

    request = RecommendationRequest(
        entity_type="restaurant",
        query="coffee",
        limit=2,
        context=TripContext(destination="Seattle"),
    )
    places = await SearchProviderPlaceAdapter(Search()).search(request, limit=4)
    assert places[0].provider == "search"
    assert places[0].rating == 4.5
    assert places[0].categories == ["cafe"]


def locality_response(name, latitude, longitude):
    return httpx.Response(
        200,
        json={
            "places": [
                {
                    "displayName": {"text": name},
                    "formattedAddress": name,
                    "types": ["locality"],
                    "location": {"latitude": latitude, "longitude": longitude},
                    "viewport": {
                        "low": {"latitude": latitude - 0.2, "longitude": longitude - 0.2},
                        "high": {"latitude": latitude + 0.2, "longitude": longitude + 0.2},
                    },
                }
            ]
        },
    )


@pytest.mark.asyncio
async def test_google_places_cleans_duration_from_conversational_destination():
    queries = []

    def handler(request):
        queries.append(json.loads(request.content)["textQuery"])
        return locality_response("Mumbai", 19.076, 72.8777)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GooglePlacesProvider(
            "google-key", client=client, base_url="https://places.test/v1"
        )
        bounds = await provider._destination_bounds("Mumbai for two weeks")

    assert bounds["low"]["latitude"] == pytest.approx(18.876)
    assert queries == ["Mumbai"]


@pytest.mark.asyncio
async def test_google_places_provider_uses_field_mask_and_normalizes_results():
    requests = []

    def handler(request):
        requests.append(request)
        city = json.loads(request.content)["textQuery"]
        if city == "Seattle":
            return locality_response(city, 47.6, -122.3)
        if city == "Paris":
            return locality_response(city, 48.85, 2.3)
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": "ChIJcafe",
                        "displayName": {"text": "Cafe"},
                        "formattedAddress": "1 Main St, Seattle, WA",
                        "location": {"latitude": 47.6, "longitude": -122.3},
                        "primaryType": "cafe",
                        "types": ["cafe", "restaurant"],
                        "rating": 4.6,
                        "userRatingCount": 120,
                        "priceLevel": "PRICE_LEVEL_MODERATE",
                        "googleMapsUri": "https://www.google.com/maps/place/Cafe",
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GooglePlacesProvider(
            "google-key", client=client, base_url="https://places.test/v1"
        )
        places = await provider.search(
            RecommendationRequest(
                entity_type="restaurant",
                query="coffee",
                context=TripContext(destination="Seattle"),
            ),
            limit=3,
        )

    assert requests[0].url == "https://places.test/v1/places:searchText"
    assert requests[0].headers["X-Goog-Api-Key"] == "google-key"
    assert set(requests[0].headers["X-Goog-FieldMask"].split(",")) == {
        "places.displayName",
        "places.formattedAddress",
        "places.location",
        "places.types",
        "places.viewport",
    }
    assert "places.googleMapsUri" in requests[1].headers["X-Goog-FieldMask"]
    payload = json.loads(requests[1].content)
    assert payload["textQuery"] == "coffee in Seattle"
    assert payload["pageSize"] == 3
    assert "locationRestriction" in payload
    assert places[0].provider == "google_places"
    assert places[0].price_level == 2
    assert places[0].website == "https://www.google.com/maps/place/Cafe"
    evidence = await provider.evidence(places[0])
    assert evidence[0].signal_type == "EXISTENCE"
    assert evidence[0].expires_at is not None
    assert evidence_expires_at("google_places", "RATING", "restaurant", evidence[0].observed_at)
    assert len(evidence) == 2


@pytest.mark.asyncio
async def test_google_places_broad_sightseeing_query_targets_landmarks():
    requests = []

    def handler(request):
        requests.append(request)
        city = json.loads(request.content)["textQuery"]
        if city == "Seattle":
            return locality_response(city, 47.6, -122.3)
        if city == "Paris":
            return locality_response(city, 48.85, 2.3)
        return httpx.Response(200, json={"places": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GooglePlacesProvider(
            "google-key", client=client, base_url="https://places.test/v1"
        )
        await provider.search(
            RecommendationRequest(
                entity_type="any",
                query="What are the famous things to do in Paris?",
                context=TripContext(destination="Paris"),
            ),
            limit=8,
        )

    payload = json.loads(requests[1].content)
    assert payload["textQuery"] == "top famous must-see landmarks and cultural attractions in Paris"
    assert payload["pageSize"] == 8
    assert "locationRestriction" in payload


@pytest.mark.asyncio
async def test_google_routes_provider_normalizes_duration_and_distance():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"routes": [{"duration": "90s", "distanceMeters": 1500}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GoogleRoutesProvider("google-key", client=client, base_url="https://routes.test")
        route = await provider.route("Start", "End", travel_mode="driving")

    assert requests[0].url == "https://routes.test/directions/v2:computeRoutes"
    assert requests[0].headers["X-Goog-FieldMask"] == "routes.duration,routes.distanceMeters"
    assert json.loads(requests[0].content)["travelMode"] == "DRIVE"
    assert route.duration_minutes == 1.5
    assert route.distance_km == 1.5
    assert route.source == "google_routes"
    assert route.verified is True


@pytest.mark.asyncio
async def test_overture_discovery_is_enriched_by_google_without_promoting_existence_to_quality():
    def overture_handler(request):
        assert request.url.params["q"] == "coffee in Seattle"
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "id": "overture-cafe",
                        "geometry": {"coordinates": [-122.3, 47.6]},
                        "properties": {
                            "id": "overture-cafe",
                            "name": "Cafe",
                            "confidence": 0.98,
                            "categories": {"primary": "cafe"},
                        },
                    }
                ]
            },
        )

    def google_handler(request):
        assert json.loads(request.content)["textQuery"] == "Cafe"
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": "ChIJCafe",
                        "displayName": {"text": "Cafe"},
                        "formattedAddress": "1 Main St, Seattle, WA",
                        "location": {"latitude": 47.6, "longitude": -122.3},
                        "primaryType": "cafe",
                        "rating": 4.7,
                        "userRatingCount": 800,
                        "businessStatus": "OPERATIONAL",
                        "googleMapsUri": "https://www.google.com/maps/place/Cafe",
                    }
                ]
            },
        )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(overture_handler)) as overture_client,
        httpx.AsyncClient(transport=httpx.MockTransport(google_handler)) as google_client,
    ):
        provider = OvertureGooglePlaceProvider(
            OverturePlaceProvider("https://overture.test/places", client=overture_client),
            GooglePlacesProvider("google-key", client=google_client),
        )
        places = await provider.search(
            RecommendationRequest(
                entity_type="restaurant",
                query="coffee",
                context=TripContext(destination="Seattle"),
            ),
            limit=1,
        )

    assert places[0].provider == "overture"
    assert places[0].provider_id == "overture-cafe"
    assert places[0].rating == 4.7
    assert places[0].metadata["google_place_id"] == "ChIJCafe"
    assert places[0].metadata["overture_confidence"] == 0.98


@pytest.mark.asyncio
async def test_place_cache_reuses_results_without_keying_on_identity():
    class CountingProvider(StaticPlaceProvider):
        def __init__(self):
            super().__init__(
                [
                    Place(
                        id="place",
                        provider="static",
                        entity_type="restaurant",
                        name="Cafe",
                    )
                ]
            )
            self.calls = 0

        async def search(self, request, *, limit):
            self.calls += 1
            return await super().search(request, limit=limit)

    now = [100.0]
    provider = CountingProvider()
    cached = CachedPlaceProvider(provider, ttl_seconds=10, clock=lambda: now[0])
    first = RecommendationRequest(
        user_id=uuid4(),
        entity_type="restaurant",
        query="coffee",
        context=TripContext(trip_id=uuid4(), destination="Seattle"),
    )
    second = first.model_copy(
        update={"user_id": uuid4(), "context": TripContext(trip_id=uuid4(), destination="Seattle")}
    )
    await cached.search(first, limit=3)
    await cached.search(second, limit=3)
    assert provider.calls == 1
    now[0] = 111
    await cached.search(second, limit=3)
    assert provider.calls == 2
    for update in ({"policy": "EXPLORER"}, {"provider_call_budget": 3}, {"limit": 10}):
        await cached.search(second.model_copy(update=update), limit=3)
    assert provider.calls == 5


@pytest.mark.asyncio
async def test_broad_sightseeing_filters_generic_transport_places():
    evidence = {"business_status": "OPERATIONAL", "existence_confidence": 0.95}
    result = await default_engine().recommend(
        StaticPlaceProvider(
            [
                Place(
                    id="hub",
                    provider="google_places",
                    provider_id="hub",
                    entity_type="activity",
                    name="Paris Travel Hub",
                    categories=["travel_agency"],
                    rating=4.8,
                    review_count=1000,
                    metadata=evidence,
                ),
                Place(
                    id="eiffel",
                    provider="google_places",
                    provider_id="eiffel",
                    entity_type="activity",
                    name="Eiffel Tower",
                    categories=["tourist_attraction", "point_of_interest"],
                    rating=4.7,
                    review_count=100000,
                    metadata=evidence,
                ),
            ]
        ),
        RecommendationRequest(
            entity_type="any",
            query="What are the famous things to do in Paris?",
            context=TripContext(destination="Paris"),
            limit=8,
        ),
        default_pack_loader().load("general"),
    )

    assert [item.place.name for item in result.results] == ["Eiffel Tower"]
    assert result.filter_reasons == {"generic_transport": 1}
