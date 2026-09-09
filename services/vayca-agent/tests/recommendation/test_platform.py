import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from vayca_agent.domain.providers import SearchResult
from vayca_agent.recommendation import (
    CachedPlaceProvider,
    GooglePlacesProvider,
    GoogleRoutesProvider,
    Place,
    RecommendationConstraints,
    RecommendationIntent,
    RecommendationPackLoader,
    RecommendationRequest,
    SearchProviderPlaceAdapter,
    StaticPlaceProvider,
    TripContext,
    default_engine,
    default_pack_loader,
    next_question,
)
from vayca_agent.services.recommendations import Option, _recommendation_pack, rank_verified_options


def test_default_packs_validate_and_questions_are_configured():
    loader = default_pack_loader()
    assert loader.validate_all() == ("general", "restaurants")
    question = next_question(loader.load("restaurants"), {"cuisine": 0.1, "dietary": 0.1})
    assert question is not None and question.id == "cuisine"


def test_pack_selection_uses_words_not_substrings():
    assert _recommendation_pack("What should we do in Seattle?").id == "general"
    assert _recommendation_pack("Where should we eat in Seattle?").id == "restaurants"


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


@pytest.mark.asyncio
async def test_google_places_provider_uses_field_mask_and_normalizes_results():
    requests = []

    def handler(request):
        requests.append(request)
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
    assert "places.googleMapsUri" in requests[0].headers["X-Goog-FieldMask"]
    assert json.loads(requests[0].content) == {"textQuery": "coffee in Seattle", "pageSize": 3}
    assert places[0].provider == "google_places"
    assert places[0].price_level == 2
    assert places[0].website == "https://www.google.com/maps/place/Cafe"
    evidence = await provider.evidence(places[0])
    assert evidence[0].signal_type == "existence"
    assert evidence[0].expires_at is not None


@pytest.mark.asyncio
async def test_google_routes_provider_normalizes_duration_and_distance():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"routes": [{"duration": "90s", "distanceMeters": 1500}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GoogleRoutesProvider(
            "google-key", client=client, base_url="https://routes.test"
        )
        route = await provider.route("Start", "End", travel_mode="driving")

    assert requests[0].url == "https://routes.test/directions/v2:computeRoutes"
    assert requests[0].headers["X-Goog-FieldMask"] == "routes.duration,routes.distanceMeters"
    assert json.loads(requests[0].content)["travelMode"] == "DRIVE"
    assert route.duration_minutes == 1.5
    assert route.distance_km == 1.5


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
