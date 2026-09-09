from vayca_agent.recommendation import parse_recommendation_query


def test_query_parser_keeps_hard_diet_and_price_constraints_separate_from_taste():
    intent, constraints = parse_recommendation_query(
        "Cute Italian vegetarian dinner near the hotel, not super expensive, within 20 minutes"
    )

    assert intent.cuisines == ["italian"]
    assert intent.vibes == ["cute"]
    assert constraints.dietary_required == ["vegetarian"]
    assert constraints.price_max == 2
    assert constraints.max_travel_minutes == 20
