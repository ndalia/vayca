from vayca_agent.services.consumer_review import review_itinerary


def test_review_itinerary_is_review_only_and_surfaces_evidence():
    view = {
        "final_state": {
            "destination": "Paris",
            "itinerary": {
                "days": [
                    {
                        "date": "2026-10-01",
                        "schedule": [],
                        "warnings": ["opening hours unavailable"],
                        "unfilled_stops": ["free time"],
                    }
                ],
                "unfulfilled_must_see": ["Louvre"],
                "intercity_transfers": [{"from": "Paris", "to": "Lyon"}],
                "notice": "Confirm live availability",
            },
        }
    }

    review = review_itinerary(view)

    assert review["status"] == "ready"
    assert review["review_only"] is True
    assert len(review["suggestions"]) == 6
    assert view["final_state"]["itinerary"]["days"][0]["schedule"] == []


def test_review_itinerary_reports_missing_draft_without_inventing_quality():
    review = review_itinerary({"final_state": {"itinerary": None}})

    assert review["status"] == "unavailable"
    assert review["suggestions"][0]["evidence"] == "final_state.itinerary is empty"
