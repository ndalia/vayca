import json

import httpx
import pytest

from vayca_agent.recommendation import (
    GooglePlacesProvider,
    RecommendationRequest,
    TripContext,
    default_engine,
    default_pack_loader,
)
from vayca_agent.recommendation.grounding import GoogleGroundingProvider
from vayca_agent.recommendation.models import RecommendationMode, SightseeingPreferences
from vayca_agent.services.recommendation_store import _place_snapshot
from vayca_agent.services.recommendations import _google_options

BOUNDS = {"low": {"latitude": 48.7, "longitude": 2.1}, "high": {"latitude": 49.0, "longitude": 2.5}}


def source(identity, name, latitude=48.85):
    return {
        "id": identity,
        "attribution": {
            "title": name + " - Google Maps",
            "url": "https://www.google.com/maps/place/" + identity,
        },
        "location": {"latitude": latitude, "longitude": 2.3},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("verify", [0, 2])
async def test_grounding_tiers_keep_scope_dietary_rules_and_a_small_call_budget(verify):
    calls = []

    def handle(request):
        calls.append(request)
        if request.url.host == "mapstools.googleapis.com":
            query = json.loads(request.content)["params"]["arguments"]["text_query"]
            assert "Paris" in query and "private" not in query
            food = "lunch" in query
            places = (
                [source(f"food{i}", f"Cafe {i}") for i in range(3)]
                if food
                else [source("museum", "Art museum"), source("london", "London museum", 51.5)]
            )
            return httpx.Response(
                200,
                json={
                    "result": {
                        "structuredContent": {
                            "places": places,
                            "summary": "**Art museum** [0] holds paintings.",
                        }
                    }
                },
            )
        if request.method == "POST":
            assert json.loads(request.content)["textQuery"] == "Paris"
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "displayName": {"text": "Paris"},
                            "types": ["locality"],
                            "location": {"latitude": 48.85, "longitude": 2.3},
                            "viewport": BOUNDS,
                        }
                    ]
                },
            )
        assert "servesVegetarianFood" in request.headers["X-Goog-FieldMask"]
        assert "editorialSummary" not in request.headers["X-Goog-FieldMask"]
        identity = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(
            200,
            json={
                "id": identity,
                "displayName": {"text": identity},
                "formattedAddress": "Paris",
                "location": {"latitude": 48.85, "longitude": 2.3},
                "types": ["restaurant"],
                "servesVegetarianFood": True,
                "rating": 5,
                "userRatingCount": 5000,
                "businessStatus": "OPERATIONAL",
                "googleMapsUri": "https://www.google.com/maps/place/" + identity,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = GoogleGroundingProvider(
            "grounding-test",
            GooglePlacesProvider("places-test", client=client),
            verification_budget=verify,
            client=client,
        )
        request = RecommendationRequest(
            query="Plan Paris",
            entity_type="any",
            context=TripContext(destination="Paris"),
            limit=8,
            mode=RecommendationMode.DISCOVERY,
            provider_call_budget=5,
            sightseeing=SightseeingPreferences(
                famous_share=0.5, stops_per_day=3, food_preferences="vegetarian"
            ),
        )
        result = await default_engine().recommend(
            provider, request, default_pack_loader().load("general")
        )
    assert result.provider_calls == len(calls) == 3 + verify
    assert all(item.place.provider_id != "london" for item in result.candidate_evaluations)
    assert (
        len([item for item in result.results if item.place.entity_type == "restaurant"]) == verify
    )
    museum = next(item.place for item in result.results if item.place.provider_id == "museum")
    assert museum.rating is None and museum.metadata["verification_level"] == "discovery"
    assert "Google Maps summary" in museum.description
    option = next(option for option in _google_options(result) if option["place_id"] == "museum")
    assert option["verification_level"] == "discovery"
    assert option["source_title"] == "Google Maps"
    snapshot = _place_snapshot(museum)
    assert snapshot["retention"] == "identifier_only"
    assert "description" not in snapshot and "latitude" not in snapshot
    assert any(item.filter_reason == "dietary_required" for item in result.candidate_evaluations)


@pytest.mark.asyncio
async def test_grounding_error_never_launches_places_discovery_fallback():
    calls = []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: calls.append(req) or httpx.Response(503))
    ) as client:
        places = GooglePlacesProvider("places-test", client=client)

        async def city(_destination):
            return BOUNDS

        places._destination_bounds = city
        provider = GoogleGroundingProvider("grounding-test", places, client=client)
        with pytest.raises(ValueError, match="no paid search fallback"):
            await provider.search(
                RecommendationRequest(
                    query="Museums",
                    entity_type="activity",
                    context=TripContext(destination="Paris"),
                ),
                limit=5,
            )
    assert len(calls) == 1 and calls[0].url.host == "mapstools.googleapis.com"
