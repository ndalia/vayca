from vayca_agent.services.runtime import _query_intent
from vayca_agent.services.trip_intake import trip_query_clues


def test_named_trip_matching_and_schedule_intent():
    assert any("SEA" in codes for _, codes in trip_query_clues("my Seattle flight"))
    assert ("airport", ["SEA"]) in trip_query_clues("weather for sea")
    assert ("flight", ["DL2635"]) in trip_query_clues("status of DL 2635")
    assert any("STL" in codes for _, codes in trip_query_clues("my St. Louis flight"))
    assert trip_query_clues("weather when I go") == []
    assert trip_query_clues("Can you check my bag allowance") == []
    assert _query_intent("What time is my Seattle flight?") == "schedule"
