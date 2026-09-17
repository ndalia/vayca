"""Focused regressions for explicit multi destination planning."""

import json
from datetime import date
from uuid import uuid4

import httpx
import pytest

from vayca_agent.recommendation import (
    GooglePlacesProvider,
    RecommendationCandidate,
    RecommendationRequest,
    TripContext,
    default_engine,
    default_pack_loader,
)
from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.sightseeing import (
    build_day_draft,
    destination_legs_question,
    parse_answer,
    parse_destination_legs,
    question_for,
)

PARIS_BOUNDS = {
    "low": {"latitude": 48.70, "longitude": 2.10},
    "high": {"latitude": 49.00, "longitude": 2.50},
}
LONDON_BOUNDS = {
    "low": {"latitude": 51.30, "longitude": -0.50},
    "high": {"latitude": 51.70, "longitude": 0.30},
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Paris and London", ["Paris", "London"]),
        ("I want to visit Paris and London", ["Paris", "London"]),
        ("Vietnam-Thailand", ["Vietnam", "Thailand"]),
        ("museums and food", None),
        ("Saint-Tropez", None),
    ],
)
def test_destination_parser_requires_explicit_destination_signal(text, expected):
    question = destination_legs_question("Paris")
    assert parse_destination_legs(text, "Paris", question) == expected


def test_country_route_question_offers_city_refinement_without_auto_selecting():
    question = destination_legs_question("Vietnam-Thailand")

    assert question["options"] == ["Route 1", "Route 2", "Route 3"]
    assert question["values"] == [
        ["Hanoi", "Bangkok"],
        ["Hanoi", "Ho Chi Minh City", "Bangkok"],
        ["Da Nang", "Bangkok", "Chiang Mai"],
    ]
    assert parse_answer(question, "Route 2") == ["Hanoi", "Ho Chi Minh City", "Bangkok"]
    assert parse_destination_legs("suggest a route", "Vietnam-Thailand", question) is None


def test_greece_starts_with_explicit_city_route_and_names_selected_cities():
    question = question_for({}, "Greece")

    assert question["key"] == "destination_legs"
    assert "Greece covers multiple places" in question["text"]
    assert question["options"] == ["Route 1", "Route 2", "Route 3"]
    assert parse_answer(question, "Route 1") == ["Athens", "Santorini"]
    assert parse_destination_legs("suggest a route", "Greece", question) == [
        "Athens",
        "Santorini",
    ]


def _scoped_option(place_id, title, leg, index):
    bounds = PARIS_BOUNDS if leg == "Paris" else LONDON_BOUNDS
    latitude = 48.82 + index * 0.01 if leg == "Paris" else 51.42 + index * 0.02
    longitude = 2.25 + index * 0.01 if leg == "Paris" else -0.15 + index * 0.03
    return {
        "place_id": place_id,
        "title": title,
        "source_url": f"https://example.test/{place_id}",
        "discovery_lane": "famous",
        "latitude": latitude,
        "longitude": longitude,
        "destination_leg": leg,
        "destination_leg_index": 0 if leg == "Paris" else 1,
        "destination_scope": {"name": leg, "bounds": bounds},
    }


def test_six_day_draft_assigns_one_city_per_day_and_keeps_transfer_open():
    view = {
        "trip": {
            "destination": "Paris",
            "starts_on": "2026-10-01",
            "ends_on": "2026-10-06",
            "timezone": "Europe/Paris",
        },
        "items": [
            {
                "id": "saved-in-wrong-city",
                "title": "Paris commitment",
                "kind": "activity",
                "status": "planned",
                "location": "Paris",
                "starts_local": "2026-10-04T12:00",
                "ends_local": "2026-10-04T13:00",
            }
        ],
    }
    options = [
        _scoped_option(f"paris-{index}", f"Paris sight {index}", "Paris", index)
        for index in range(6)
    ] + [
        _scoped_option(f"london-{index}", f"London sight {index}", "London", index)
        for index in range(6)
    ]

    draft = build_day_draft(
        options,
        view,
        SightseeingPreferences(
            famous_share=1,
            stops_per_day=1,
            destination_legs=["Paris", "London"],
        ),
    )

    assert draft["destination_legs"] == ["Paris", "London"]
    assert draft["route_mode"] == "multi_destination"
    assert [day["destination"] for day in draft["days"]] == [
        "Paris",
        "Paris",
        "Paris",
        "London",
        "London",
        "London",
    ]
    assert [day["timezone"] for day in draft["days"]] == [
        "Europe/Paris",
        "Europe/Paris",
        "Europe/Paris",
        "Europe/London",
        "Europe/London",
        "Europe/London",
    ]

    selected = [index for day in draft["days"] for index in day["option_indices"]]
    assert len(selected) == len(set(selected))
    for day in draft["days"]:
        assert all(
            options[index]["destination_leg"] == day["destination"]
            for index in day["option_indices"]
        )
    assert draft["days"][3]["option_indices"] == []
    assert draft["days"][3]["existing_item_ids"] == ["saved-in-wrong-city"]
    assert any("another route city" in warning for warning in draft["days"][3]["warnings"])

    transfer = draft["days"][3]["open_transfer"]
    assert transfer == {
        "from_destination": "Paris",
        "to_destination": "London",
        "from_date": "2026-10-03",
        "to_date": "2026-10-04",
        "status": "open",
        "travel_minutes": None,
        "travel_source": "unverified",
        "verified": False,
        "note": "Intercity travel is open; add and verify the transfer before approval.",
    }
    assert draft["intercity_transfers"] == [transfer]


def _city_response(name, latitude, longitude, bounds):
    return {
        "displayName": {"text": name},
        "formattedAddress": name,
        "types": ["locality"],
        "location": {"latitude": latitude, "longitude": longitude},
        "viewport": bounds,
    }


def _place_response(place_id, name, latitude, longitude):
    return {
        "id": place_id,
        "displayName": {"text": name},
        "formattedAddress": name,
        "types": ["museum", "tourist_attraction"],
        "primaryType": "museum",
        "location": {"latitude": latitude, "longitude": longitude},
        "googleMapsUri": f"https://maps.google.test/{place_id}",
        "rating": 4.7,
        "userRatingCount": 120,
    }


@pytest.mark.asyncio
async def test_google_retrieval_queries_and_bounds_each_route_leg():
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        query = body["textQuery"]
        if query == "Paris":
            return httpx.Response(
                200,
                json={"places": [_city_response("Paris", 48.85, 2.35, PARIS_BOUNDS)]},
            )
        if query == "London":
            return httpx.Response(
                200,
                json={"places": [_city_response("London", 51.50, -0.10, LONDON_BOUNDS)]},
            )
        city = "Paris" if " in Paris" in query else "London"
        return httpx.Response(
            200,
            json={
                "places": [
                    _place_response(
                        f"{city.lower()}-museum",
                        f"{city} Museum",
                        48.86 if city == "Paris" else 51.52,
                        2.34 if city == "Paris" else -0.08,
                    )
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GooglePlacesProvider(
            "test-key", client=client, base_url="https://places.test/v1"
        )
        places = await provider.search(
            RecommendationRequest(
                entity_type="any",
                query="Plan Paris and London",
                context=TripContext(destination="Paris"),
                limit=4,
                provider_call_budget=4,
                sightseeing=SightseeingPreferences(
                    famous_share=1,
                    stops_per_day=1,
                    interests=["culture"],
                    destination_legs=["Paris", "London"],
                ),
            ),
            limit=4,
        )

    assert {place.metadata["destination_leg"] for place in places} == {"Paris", "London"}
    assert {place.metadata["destination_leg_index"] for place in places} == {0, 1}
    assert {place.metadata["destination_scope"]["name"] for place in places} == {
        "Paris",
        "London",
    }
    assert provider.last_search_provider_calls == 4
    bounds_requests = requests[::2]
    search_requests = requests[1::2]
    assert bounds_requests == [
        {"textQuery": "Paris", "pageSize": 3, "languageCode": "en"},
        {"textQuery": "London", "pageSize": 3, "languageCode": "en"},
    ]
    assert {request["textQuery"].split(" in ")[-1] for request in search_requests} == {
        "Paris",
        "London",
    }
    assert all("locationRestriction" in request for request in search_requests)
    assert {
        json.dumps(request["locationRestriction"]["rectangle"], sort_keys=True)
        for request in search_requests
    } == {
        json.dumps(PARIS_BOUNDS, sort_keys=True),
        json.dumps(LONDON_BOUNDS, sort_keys=True),
    }

    # Even when the first city supplies more candidates, retain the other city.
    candidates = [
        place.model_copy(update={"id": f"{place.id}-{index}", "name": f"{place.name} {index}"})
        for place in places
        for index in range(3 if place.metadata["destination_leg"] == "Paris" else 1)
    ]
    result = default_engine().rank(
        RecommendationRequest(
            entity_type="any",
            query="Plan Paris and London",
            limit=2,
            sightseeing=SightseeingPreferences(
                famous_share=1, stops_per_day=1, destination_legs=["Paris", "London"]
            ),
        ),
        [
            RecommendationCandidate(place=place, retrieval_position=index)
            for index, place in enumerate(candidates, 1)
        ],
        default_pack_loader().load("general"),
    )
    assert [item.place.metadata["destination_leg"] for item in result.results] == [
        "Paris",
        "London",
    ]


def test_approval_retains_destination_timezone_and_unknown_zones_stay_open():
    from vayca_agent.services.itinerary_drafts import DraftDayApproval, _build_plan

    plan = _build_plan(
        _scoped_option("london", "London Museum", "London", 0),
        {
            "option_index": 0,
            "starts_local": "2026-10-04T09:00",
            "visit_minutes": 60,
            "timezone": "Europe/London",
        },
        day=date(2026, 10, 4),
        draft={"draft_id": str(uuid4()), "version": 1},
        data=DraftDayApproval(draft_version=1, request_id=uuid4()),
        trip_id=uuid4(),
        user_id=uuid4(),
        timezone="Europe/Paris",
    )
    assert plan.timezone == "Europe/London"
    assert plan.provenance["destination_leg"] == "London"
    view = {
        "trip": {
            "destination": "Paris",
            "starts_on": "2026-10-01",
            "ends_on": "2026-10-02",
            "timezone": "Europe/Paris",
        },
        "items": [],
    }
    preferences = SightseeingPreferences(
        famous_share=1, stops_per_day=1, destination_legs=["Paris", "Unknown City"]
    )
    draft = build_day_draft([], view, preferences)
    assert draft["days"][1]["schedule"] == []
    assert draft["days"][1]["timezone"] is None
    assert any("timezone" in warning for warning in draft["days"][1]["warnings"])
    view["trip"]["ends_on"] = "2026-10-01"
    with pytest.raises(ValueError, match="at least one day"):
        build_day_draft([], view, preferences)
