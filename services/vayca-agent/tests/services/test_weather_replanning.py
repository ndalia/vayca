from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from vayca_agent.domain.providers import WeatherDailyForecast, WeatherForecast
from vayca_agent.services.itinerary_replanning import (
    ReplanIntent,
    _affected_items,
    _candidate_options,
    _state_changes,
    _validate_plans,
    _weather_evidence,
    _weather_sensitive,
    fetch_replan_weather,
    is_replan_request,
    parse_replan_request,
)
from vayca_agent.services.plan_conversation import plan_intent
from vayca_agent.services.plans import PlanConflict

DAY = "2030-04-15"
NOW = datetime(2030, 4, 15, 12, tzinfo=UTC)


def _view():
    def item(item_id, title, kind, start, *, status="planned", editable=True, outdoor=None):
        value = {
            "id": item_id,
            "title": title,
            "kind": kind,
            "status": status,
            "editable": editable,
            "starts_local": f"{DAY}T{start:02d}:00",
            "ends_local": f"{DAY}T{start + 1:02d}:00",
            "starts_at": f"{DAY}T{start:02d}:00:00+00:00",
            "ends_at": f"{DAY}T{start + 1:02d}:00:00+00:00",
            "timezone": "UTC",
        }
        if outdoor is not None:
            value["outdoor"] = outdoor
        return value

    return {
        "trip": {
            "timezone": "UTC",
            "destination": "Paris",
            "starts_on": DAY,
            "ends_on": DAY,
        },
        "items": [
            item("breakfast", "Breakfast cafe", "dining", 9),
            item("viewpoint", "Hilltop viewpoint", "activity", 14, outdoor=True),
            item("museum", "City Museum", "activity", 16, outdoor=False),
            item("dinner", "Dinner reservation", "dining", 19, status="booked"),
        ],
    }


@pytest.mark.parametrize(
    ("message", "condition"),
    [
        ("It's raining this afternoon; move outdoor plans inside.", "rain"),
        ("A storm is coming tonight; replan the evening.", "storm"),
        ("The weather delay hit the afternoon; keep dinner fixed.", "weather_delay"),
    ],
)
def test_weather_change_is_normalized_as_actionable_context(message, condition):
    intent = parse_replan_request(message)

    assert intent is not None
    assert intent.weather_change == condition
    assert is_replan_request(message)


@pytest.mark.parametrize(
    "message",
    [
        "What's the weather tomorrow?",
        "Will it rain in Paris?",
        "Weather for my trip",
        "It's raining",
        "The forecast says rain tomorrow",
        "weather forecast for Paris says rain",
        "No rain; move the plan inside.",
        "There is no rain, so keep the outdoor plan.",
    ],
)
def test_weather_questions_stay_on_read_only_route(message):
    assert parse_replan_request(message) is None
    assert not is_replan_request(message)


def test_actionable_weather_enters_replan_route():
    assert plan_intent("The weather delay changed the afternoon; replan indoors.") == "replan"
    assert plan_intent("I don't want rain to change the plan.") is None


def test_negated_weather_is_not_recorded_as_a_weather_change():
    intent = parse_replan_request("It isn't raining; replan the afternoon.")

    assert intent is not None
    assert intent.weather_change is None


def test_later_affirmative_weather_clause_wins_over_negated_condition():
    intent = parse_replan_request("No rain, but a storm is coming; replan indoors.")

    assert intent is not None
    assert intent.weather_change == "storm"


def test_weather_only_invalidation_preserves_indoor_and_fixed_items():
    view = _view()
    intent = parse_replan_request("It's raining this afternoon; move outdoor plans inside.")
    assert intent is not None

    affected, preserved = _affected_items(view, DAY, intent, NOW)

    assert [item["id"] for item in affected] == ["viewpoint"]
    assert {item["id"] for item in preserved} == {"breakfast", "museum", "dinner"}


def test_weather_state_includes_provider_neutral_evidence():
    intent = parse_replan_request("The weather delay hit the afternoon; keep dinner fixed.")
    assert intent is not None
    weather = WeatherForecast(
        latitude=48.8,
        longitude=2.3,
        forecast_at=NOW,
        summary="heavy rain",
        precipitation_probability=0.8,
        source="fixture-weather",
    )

    state, metadata = _state_changes(_view(), DAY, intent, NOW, weather)

    assert state.weather is not None
    assert state.weather.condition == "weather_delay"
    assert state.weather.source == "user_report"
    assert state.weather.authority == "user_report"
    assert state.weather.precipitation_probability == 0.8
    assert state.weather.target_date == date.fromisoformat(DAY)
    assert "context:weather" in metadata.dependencies


def test_user_weather_report_keeps_authority_when_provider_disagrees():
    intent = parse_replan_request("It's raining this afternoon; move outdoor plans inside.")
    assert intent is not None
    weather = WeatherForecast(
        latitude=48.8,
        longitude=2.3,
        forecast_at=NOW,
        fetched_at=NOW,
        summary="clear sky",
        precipitation_probability=0,
        source="fixture-weather",
    )

    evidence = _weather_evidence(intent, weather, target_date=DAY)

    assert evidence is not None
    assert evidence.condition == "rain"
    assert evidence.authority == "user_report"
    assert evidence.source == "user_report"
    assert evidence.provider_condition == "clear"
    assert evidence.target_date == date.fromisoformat(DAY)
    assert evidence.fetched_at == NOW


def test_weather_candidates_prefer_indoor_and_skip_known_outdoor():
    intent = ReplanIntent(raw="It's raining; replan this afternoon.", weather_change="rain")
    options = [
        {"title": "Garden", "kind": "activity", "outdoor": True},
        {"title": "Museum", "kind": "activity", "outdoor": False},
        {"title": "Unknown place", "kind": "activity"},
    ]

    candidates = _candidate_options(options, intent)

    assert [option["title"] for option in candidates] == ["Museum", "Unknown place", "Garden"]


def test_nested_plan_provenance_marks_existing_item_weather_sensitive():
    assert _weather_sensitive(
        {"title": "Unclassified stop", "provenance": {"weather_sensitive": True}}
    )


def test_acceptance_validation_rejects_weather_sensitive_replacement():
    plan = {
        "title": "Garden",
        "kind": "activity",
        "status": "planned",
        "timezone": "UTC",
        "location": "Paris",
        "starts_local": f"{DAY}T14:00",
        "duration_minutes": 45,
        "provenance": {"weather_sensitive": True},
    }
    evidence = {"condition": "rain", "source": "user_message", "confidence": 0.65}

    with pytest.raises(PlanConflict, match="unsuitable for the reported weather"):
        _validate_plans(
            [plan],
            [],
            set(),
            now=NOW,
            timezone="UTC",
            day=DAY,
            weather=evidence,
        )


def test_acceptance_validation_rejects_mismatched_weather_day():
    plan = {
        "title": "Museum",
        "kind": "activity",
        "status": "planned",
        "timezone": "UTC",
        "location": "Paris",
        "starts_local": f"{DAY}T14:00",
        "duration_minutes": 45,
    }

    with pytest.raises(PlanConflict, match="different itinerary day"):
        _validate_plans(
            [plan],
            [],
            set(),
            now=NOW,
            timezone="UTC",
            day=DAY,
            weather={
                "condition": "rain",
                "source": "provider",
                "authority": "provider",
                "confidence": 0.85,
                "target_date": "2030-04-16",
            },
        )


@pytest.mark.asyncio
async def test_weather_provider_refresh_is_best_effort():
    forecast = WeatherForecast(
        latitude=48.8,
        longitude=2.3,
        forecast_at=NOW,
        summary="rain",
        source="fixture-weather",
    )

    class Coordinator:
        async def get_weather(self, location, *, date, days):
            assert location == "Paris"
            assert date is not None and days == 1
            return forecast

    data = SimpleNamespace(text="It's raining this afternoon; replan indoors.", day=None)
    result = await fetch_replan_weather(Coordinator(), _view(), data)

    assert result == forecast


@pytest.mark.asyncio
async def test_coordinate_weather_refresh_uses_resolved_local_day():
    view = _view()
    view["trip"]["ends_on"] = "2030-04-16"
    view["items"][1].update(
        starts_local="2030-04-16T14:00",
        ends_local="2030-04-16T15:00",
        starts_at="2030-04-16T14:00:00+00:00",
        ends_at="2030-04-16T15:00:00+00:00",
        latitude=48.8,
        longitude=2.3,
    )
    calls = []

    class Provider:
        async def forecast(self, latitude, longitude, *, at):
            calls.append((latitude, longitude, at))
            return WeatherForecast(
                latitude=latitude,
                longitude=longitude,
                forecast_at=at,
                summary="rain",
                source="fixture-weather",
            )

    class Coordinator:
        provider_registry = SimpleNamespace(weather=Provider())

        async def get_weather(self, location, *, date, days):
            raise RuntimeError("location capability unavailable")

    data = SimpleNamespace(text="The weather changed tomorrow; replan indoors.", day=None)
    result = await fetch_replan_weather(Coordinator(), view, data, now=NOW)

    assert result is not None
    assert calls and calls[0][2].date() == date(2030, 4, 16)


@pytest.mark.asyncio
async def test_location_weather_refresh_rejects_forecast_for_wrong_day():
    view = _view()
    view["trip"]["ends_on"] = "2030-04-16"

    class Coordinator:
        async def get_weather(self, location, *, date, days):
            assert location == "Paris"
            assert date.isoformat() == "2030-04-16"
            return WeatherForecast(
                latitude=48.8,
                longitude=2.3,
                forecast_at=NOW,
                summary="rain",
                source="fixture-weather",
            )

    data = SimpleNamespace(text="The weather changed tomorrow; replan indoors.", day=None)
    assert await fetch_replan_weather(Coordinator(), view, data, now=NOW) is None


@pytest.mark.asyncio
async def test_location_weather_refresh_rejects_daily_payload_missing_target_day():
    view = _view()
    view["trip"]["ends_on"] = "2030-04-16"

    class Coordinator:
        async def get_weather(self, location, *, date, days):
            return WeatherForecast(
                latitude=48.8,
                longitude=2.3,
                forecast_at=datetime(2030, 4, 16, 12, tzinfo=UTC),
                summary="rain",
                source="fixture-weather",
                daily_forecasts=[WeatherDailyForecast(date=datetime(2030, 4, 15).date())],
            )

    data = SimpleNamespace(text="The weather changed tomorrow; replan indoors.", day=None)
    assert await fetch_replan_weather(Coordinator(), view, data, now=NOW) is None


@pytest.mark.asyncio
async def test_coordinate_weather_refresh_ignores_coordinates_from_other_days():
    view = _view()
    view["trip"]["ends_on"] = "2030-04-16"
    view["items"][0].update(latitude=40.7, longitude=-74.0)
    view["items"][1].update(
        starts_local="2030-04-16T14:00",
        ends_local="2030-04-16T15:00",
        starts_at="2030-04-16T14:00:00+00:00",
        ends_at="2030-04-16T15:00:00+00:00",
        latitude=48.8,
        longitude=2.3,
    )
    calls = []

    class Provider:
        async def forecast(self, latitude, longitude, *, at):
            calls.append((latitude, longitude))
            return WeatherForecast(
                latitude=latitude,
                longitude=longitude,
                forecast_at=at,
                summary="rain",
                source="fixture-weather",
            )

    class Coordinator:
        provider_registry = SimpleNamespace(weather=Provider())

        async def get_weather(self, location, *, date, days):
            raise RuntimeError("location capability unavailable")

    data = SimpleNamespace(text="The weather changed tomorrow; replan indoors.", day=None)
    result = await fetch_replan_weather(Coordinator(), view, data, now=NOW)

    assert result is not None
    assert calls == [(48.8, 2.3)]


@pytest.mark.asyncio
async def test_coordinate_weather_refresh_rejects_out_of_range_forecast():
    view = _view()
    view["trip"]["ends_on"] = "2030-04-16"
    view["items"][1].update(
        starts_local="2030-04-16T14:00",
        ends_local="2030-04-16T15:00",
        starts_at="2030-04-16T14:00:00+00:00",
        ends_at="2030-04-16T15:00:00+00:00",
        latitude=48.8,
        longitude=2.3,
    )

    class Provider:
        async def forecast(self, latitude, longitude, *, at):
            return WeatherForecast(
                latitude=latitude,
                longitude=longitude,
                forecast_at=NOW,
                summary="rain",
                source="fixture-weather",
            )

    class Coordinator:
        provider_registry = SimpleNamespace(weather=Provider())

        async def get_weather(self, location, *, date, days):
            raise RuntimeError("location capability unavailable")

    data = SimpleNamespace(text="The weather changed tomorrow; replan indoors.", day=None)
    assert await fetch_replan_weather(Coordinator(), view, data, now=NOW) is None


@pytest.mark.asyncio
async def test_weather_provider_failure_leaves_user_report_available():
    class Coordinator:
        async def get_weather(self, location, *, date, days):
            raise RuntimeError("provider unavailable")

    data = SimpleNamespace(text="It's raining this afternoon; replan indoors.", day=None)
    result = await fetch_replan_weather(Coordinator(), _view(), data)

    assert result is None
