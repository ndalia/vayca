from vayca_agent.recommendation import is_broad_sightseeing_request, parse_recommendation_query


def test_broad_sightseeing_queries_get_a_destination_starter_set():
    for query in (
        "What are the famous things to do in Paris?",
        "Give me a full itinerary for Paris",
        "I want more recs for Paris",
        "What is there to do in Paris?",
        "Give me the Paris bucket list",
    ):
        assert is_broad_sightseeing_request(query)
    assert not is_broad_sightseeing_request("Find a famous restaurant in Paris")
    assert not is_broad_sightseeing_request("How do I transfer at the Paris airport?")


def test_query_parser_keeps_hard_diet_and_price_constraints_separate_from_taste():
    intent, constraints = parse_recommendation_query(
        "Cute Italian vegetarian dinner near the hotel, not super expensive, within 20 minutes"
    )

    assert intent.cuisines == ["italian"]
    assert intent.vibes == ["cute"]
    assert constraints.dietary_required == ["vegetarian"]
    assert constraints.price_max == 2
    assert constraints.max_travel_minutes == 20
