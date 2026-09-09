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
from vayca_agent.services.sightseeing import (
    QUESTIONS,
    _opening_windows,
    build_day_draft,
    parse_answer,
)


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
@pytest.mark.parametrize(
    "interests",
    [
        ["culture"],
        ["food"],
        ["outdoors"],
        ["food", "outdoors"],
        ["culture", "food", "outdoors"],
    ],
)
async def test_google_planning_retrieves_multiple_categories_with_bounded_calls(interests):
    queries = []

    def respond(request):
        import json

        assert "places.regularOpeningHours" in request.headers["X-Goog-FieldMask"]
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
                        "regularOpeningHours": {"periods": [{"open": {"day": 0}}]},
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
                sightseeing=SightseeingPreferences(
                    famous_share=0.5, stops_per_day=5, interests=interests
                ),
            ),
            default_pack_loader().load("general"),
        )
    places = [item.place for item in result.candidate_evaluations]
    assert len(queries) == provider.last_search_provider_calls == 8
    assert len(places) == result.retrieved_count == 160
    assert {p.metadata["discovery_lane"] for p in places} == {"famous", "local"}
    assert all(q["pageSize"] == 20 and q["textQuery"].endswith("in Paris") for q in queries)
    assert all(p.metadata["regular_opening_hours"] for p in places)
    assert {p.metadata["search_interest"] for p in places} == set(interests)
    text = " ".join(q["textQuery"] for q in queries)
    assert ("museums" in text) == ("culture" in interests)
    assert ("food" in text) == ("food" in interests)
    assert ("gardens" in text) == ("outdoors" in interests)


def test_interests_accept_combinations_but_do_not_guess_negative_or_unknown_answers():
    from pydantic import ValidationError

    from vayca_agent.recommendation.providers import _request_cache_key

    question = QUESTIONS[2]
    assert parse_answer(question, "I love museums and parks") == ["culture", "outdoors"]
    assert parse_answer(question, "food & local life") == ["food"]
    assert parse_answer(question, "a bit of everything") == ["culture", "food", "outdoors"]
    assert parse_answer(question, "", 2) == ["outdoors"]
    assert parse_answer(question, "I don't like museums") is None
    assert parse_answer(question, "museums and scuba diving") is None
    assert parse_answer(question, "what is the weather in Paris?") is None
    base = SightseeingPreferences(famous_share=0.5, stops_per_day=3)
    assert base.interests == ["culture", "food", "outdoors"]  # Older saved drafts still load.
    for interests in ([], ["unknown"]):
        with pytest.raises(ValidationError):
            SightseeingPreferences(famous_share=0.5, stops_per_day=3, interests=interests)
    request = RecommendationRequest(query="Plan Paris", entity_type="any", sightseeing=base)
    food = request.model_copy(
        update={
            "sightseeing": SightseeingPreferences(
                famous_share=0.5, stops_per_day=3, interests=["food"]
            )
        }
    )
    assert _request_cache_key(request, 100) != _request_cache_key(food, 100)


def test_timed_drafts_respect_hours_durations_meals_and_reuse_closed_candidates_later():
    view = example_view()
    view["trip"]["ends_on"] = "2026-10-02"
    options = example_options()[:10]
    for option in options:
        option["categories"] = ["museum"]
        option["regular_opening_hours"] = {
            "periods": [{"open": {"day": 5, "hour": 9}, "close": {"day": 5, "hour": 18}}]
        }
    draft = build_day_draft(options, view, SightseeingPreferences(famous_share=1, stops_per_day=5))
    assert draft["days"][0]["schedule"] == []  # Closed Thursday, retained for Friday.
    schedule = draft["days"][1]["schedule"]
    assert len(schedule) == 3  # Five two-hour visits cannot fit a nine-hour day.
    assert draft["planned_count"] == 3
    for stop in schedule:
        assert stop["visit_minutes"] == 120
        assert stop["hours_status"] == "regular_hours"
        assert stop["ends_local"] <= "2026-10-02T18:00"
        assert (
            stop["ends_local"] <= "2026-10-02T12:30" or stop["starts_local"] >= "2026-10-02T13:30"
        )
    assert schedule[1]["travel_minutes"] > 0


def test_existing_bookings_block_time_across_midnight_in_trip_timezone_without_mutation():
    from copy import deepcopy

    view = example_view()
    view["trip"].update(ends_on="2026-10-01", timezone="Europe/Paris")
    view["items"] = [
        {
            "id": "flight",
            "title": "Overnight flight",
            "kind": "flight",
            "status": "planned",
            "starts_at": "2026-09-30T22:00:00+00:00",
            "ends_at": "2026-10-01T08:00:00+00:00",
            "starts_local": "2026-09-30T15:00",
            "ends_local": "2026-10-01T10:00",
        },
        {
            "id": "lunch",
            "title": "Lunch booking",
            "kind": "dining",
            "status": "planned",
            "starts_local": "2026-10-01T12:00",
            "ends_local": "2026-10-01T14:00",
        },
        {
            "id": "hotel",
            "title": "Hotel",
            "kind": "hotel",
            "status": "planned",
            "starts_local": "2026-10-01T00:00",
            "ends_local": "2026-10-02T23:00",
        },
    ]
    original = deepcopy(view)
    draft = build_day_draft(
        example_options(), view, SightseeingPreferences(famous_share=1, stops_per_day=5)
    )
    day = draft["days"][0]
    assert day["existing_item_ids"] == ["flight", "lunch"]
    assert day["schedule"][0]["starts_local"] == "2026-10-01T14:30"
    assert day["schedule"][0]["travel_source"] == "unknown_transfer"
    assert day["schedule"][0]["travel_minutes"] is None
    assert len(day["schedule"]) == 3
    assert day["warnings"]
    assert view == original
    del view["items"][0]["ends_at"]
    del view["items"][0]["ends_local"]
    draft = build_day_draft(
        example_options(), view, SightseeingPreferences(famous_share=1, stops_per_day=5)
    )
    assert draft["planned_count"] == 0  # Unknown flight end is not free time.


@pytest.mark.parametrize(
    "periods,day,windows,status",
    [
        ([{"open": {"day": 0}}], "2026-10-01", [(0, 1440)], "regular_hours"),
        (
            [{"open": {"day": 6, "hour": 22}, "close": {"day": 0, "hour": 10}}],
            "2026-10-04",
            [(0, 600)],
            "regular_hours",
        ),
        ([], "2026-10-01", [], "regular_hours"),
        ([{"open": {"day": 4, "hour": 25}}], "2026-10-01", [(0, 1440)], "unknown"),
        ([{"open": {}}], "2026-10-01", [(0, 1440)], "unknown"),
        (None, "2026-10-01", [(0, 1440)], "unknown"),
    ],
)
def test_regular_hours_handle_week_wrap_and_missing_evidence(periods, day, windows, status):
    assert _opening_windows({"regular_opening_hours": {"periods": periods}}, day) == (
        windows,
        status,
    )
