import httpx
import pytest

from vayca_agent.recommendation import (
    GooglePlacesProvider,
    RecommendationRequest,
    TripContext,
    default_engine,
    default_pack_loader,
)
from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.sightseeing import QUESTIONS, build_day_draft, parse_answer


def example_view():
    return {"trip": {"starts_on": "2026-10-01", "ends_on": "2026-10-10"}, "items": []}


def example_options():
    return [
        {
            "title": f"Place {i}",
            "place_id": str(i),
            "source_url": f"https://example.com/{i}",
            "discovery_lane": "famous" if i < 40 else "local",
            "latitude": 48.85 + (i % 10) * 0.001,
            "longitude": 2.3 + (i // 10) * 0.001,
        }
        for i in range(80)
    ]


@pytest.mark.parametrize("pace,expected", [(3, 30), (5, 50)])
def test_ten_days_scale_distinct_places_and_respect_mix(pace, expected):
    options = example_options()
    options.append(options[0])
    draft = build_day_draft(
        options, example_view(), SightseeingPreferences(famous_share=0.6, stops_per_day=pace)
    )
    indices = [i for day in draft["days"] for i in day["option_indices"]]
    assert len(indices) == len(set(indices)) == expected
    assert draft["famous_count"] == round(expected * 0.6)
    assert len(draft["days"]) == 10
    assert all(len(day["option_indices"]) == pace for day in draft["days"])


def test_geographic_groups_preserve_existing_plans_and_report_shortfalls():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-02"
    view["items"] = [
        {
            "id": "existing",
            "title": "Place 0",
            "kind": "activity",
            "status": "planned",
            "starts_local": "2026-10-01T12:00",
        }
    ]
    options = example_options()[:6]
    for option in options[3:]:
        option["latitude"] += 1  # distant second cluster
    options.append({**options[1], "place_id": "unknown", "latitude": None})
    draft = build_day_draft(options, view, SightseeingPreferences(famous_share=1, stops_per_day=3))
    assert draft["target_count"] == draft["planned_count"] == 5
    assert set(draft["days"][0]["option_indices"]) == {1, 2}
    assert set(draft["days"][1]["option_indices"]) == {3, 4, 5}
    assert draft["days"][0]["existing_item_ids"] == ["existing"]
    short = build_day_draft(
        options[:2], view, SightseeingPreferences(famous_share=1, stops_per_day=3)
    )
    assert short["planned_count"] == 1
    assert sum(day["unfilled_stops"] for day in short["days"]) == 4


def test_answers_accept_explicit_weights_and_pace_without_guessing():
    assert parse_answer(QUESTIONS[0], "I want 70% famous and 30% niche") == 0.7
    assert parse_answer(QUESTIONS[0], "80% local") == pytest.approx(0.2)
    assert parse_answer(QUESTIONS[1], "5 things per day") == 5
    assert parse_answer(QUESTIONS[1], "balanced") == 3
    assert parse_answer(QUESTIONS[1], "many") is None
    assert parse_answer(QUESTIONS[0], "101% famous") is None
    assert parse_answer(QUESTIONS[1], "", -1) is None


def test_outlying_sight_does_not_leave_city_days_empty_when_reserves_exist():
    options = example_options()
    options[0]["latitude"] = 49.9
    draft = build_day_draft(
        options, example_view(), SightseeingPreferences(famous_share=0.5, stops_per_day=5)
    )
    indices = [i for day in draft["days"] for i in day["option_indices"]]
    assert draft["planned_count"] == 50
    assert 0 not in indices


@pytest.mark.asyncio
async def test_google_planning_retrieves_multiple_categories_with_bounded_calls():
    queries = []

    def respond(request):
        import json

        query = json.loads(request.content)
        queries.append(query)
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": f"{len(queries)}-{i}",
                        "displayName": {"text": f"Place {len(queries)}-{i}"},
                        "location": {"latitude": 48.85, "longitude": 2.3},
                    }
                    for i in range(20)
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = GooglePlacesProvider("test-key", client=client)
        result = await default_engine().recommend(
            provider,
            RecommendationRequest(
                query="Plan my Paris sightseeing",
                entity_type="any",
                limit=100,
                context=TripContext(destination="Paris"),
                provider_call_budget=8,
                sightseeing=SightseeingPreferences(famous_share=0.5, stops_per_day=5),
            ),
            default_pack_loader().load("general"),
        )
    places = [item.place for item in result.candidate_evaluations]
    assert len(queries) == provider.last_search_provider_calls == 8
    assert len(places) == result.retrieved_count == 160
    assert {p.metadata["discovery_lane"] for p in places} == {"famous", "local"}
    assert all(q["pageSize"] == 20 and q["textQuery"].endswith("in Paris") for q in queries)
