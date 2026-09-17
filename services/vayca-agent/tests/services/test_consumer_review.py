from vayca_agent.services.consumer_review import (
    build_consumer_review,
    itinerary_fingerprint,
    review_itinerary,
)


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
    assert len(review["itinerary_fingerprint"]) == 64
    assert view["final_state"]["itinerary"]["days"][0]["schedule"] == []


def test_review_itinerary_reports_missing_draft_without_inventing_quality():
    review = review_itinerary({"final_state": {"itinerary": None}})

    assert review["status"] == "unavailable"
    assert review["suggestions"][0]["evidence"] == "final_state.itinerary is empty"


def test_itinerary_fingerprint_binds_trip_context_and_draft_revision():
    view = {
        "final_state": {
            "active_trip_id": "trip-a",
            "destination": "Paris",
            "starts_on": "2026-10-01",
            "ends_on": "2026-10-07",
            "itinerary_revision": "2026-09-16T09:00:00+00:00",
            "itinerary_draft_id": "draft-a",
            "itinerary_version": 2,
            "itinerary": {"days": []},
        }
    }

    assert itinerary_fingerprint(view) != itinerary_fingerprint(
        {
            "final_state": {
                **view["final_state"],
                "active_trip_id": "trip-b",
            }
        }
    )
    assert itinerary_fingerprint(view) != itinerary_fingerprint(
        {
            "final_state": {
                **view["final_state"],
                "itinerary_revision": "2026-09-16T09:05:00+00:00",
            }
        }
    )


def test_luna_review_is_persisted_only_for_the_matching_itinerary() -> None:
    view = {"final_state": {"itinerary": {"days": [{"date": "2026-10-01"}]}}}
    fingerprint = itinerary_fingerprint(view)
    stored = {
        "status": "ready",
        "model": "gpt-5.6-luna",
        "itinerary_fingerprint": fingerprint,
        "review_only": True,
        "suggestions": [
            {
                "title": "Add a buffer",
                "suggestion": "Leave time between activities.",
                "evidence": "days[2026-10-01].schedule is dense",
                "impact": "medium",
                "confidence": 0.9,
            }
        ],
    }

    review = build_consumer_review(view, stored)
    stale = build_consumer_review(
        {
            "final_state": {"itinerary": {"days": [{"date": "2026-10-02"}]}},
        },
        stored,
    )

    assert review["luna"]["status"] == "ready"
    assert review["suggestions"][-1]["title"] == "Add a buffer"
    assert stale["luna"]["reason"] == "itinerary_changed"
