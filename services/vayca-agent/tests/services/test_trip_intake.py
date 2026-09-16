from vayca_agent.services.runtime import _query_intent
from vayca_agent.services.trip_intake import airport_city, trip_query_clues


def test_named_trip_matching_and_schedule_intent():
    assert any("SEA" in codes for _, codes in trip_query_clues("my Seattle flight"))
    assert ("airport", ["SEA"]) in trip_query_clues("weather for sea")
    assert ("airport", ["STL"]) in trip_query_clues("Open my stl itinerary")
    assert ("airport", ["SFO"]) in trip_query_clues("open my sfo itinerary")
    assert trip_query_clues("show my day trip") == []
    assert ("flight", ["DL2635"]) in trip_query_clues("status of DL 2635")
    assert any("STL" in codes for _, codes in trip_query_clues("my St. Louis flight"))
    assert trip_query_clues("weather when I go") == []
    assert trip_query_clues("Can you check my bag allowance") == []
    assert _query_intent("What time is my Seattle flight?") == "schedule"


def test_airport_city_resolves_places_destination() -> None:
    assert airport_city("ORD") == "Chicago"
