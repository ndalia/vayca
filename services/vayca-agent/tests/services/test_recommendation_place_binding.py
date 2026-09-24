from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from vayca_agent.services.itinerary_replanning import _plan_for_stop
from vayca_agent.services.plans import PlanCreate, _verified_canonical_place_id
from vayca_agent.services.recommendation_store import _include_external_identities
from vayca_agent.services.recommendations import _attach_canonical_place_ids


def test_recommendation_options_keep_only_unambiguous_canonical_place_bindings():
    google_place_id, web_place_id, ambiguous_a, ambiguous_b, request_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    options = _attach_canonical_place_ids(
        [
            {"place_id": "ChIJmuseum", "source_url": "https://maps.example/museum"},
            {
                "source_url": "https://example.com/cafe?utm_source=search",
            },
            {"place_id": "duplicate-id", "source_url": "https://example.com/other"},
        ],
        {
            ("google_places", "ChIJmuseum"): google_place_id,
            ("web_search", "https://example.com/cafe"): web_place_id,
            ("provider_a", "duplicate-id"): ambiguous_a,
            ("provider_b", "duplicate-id"): ambiguous_b,
        },
        request_id,
    )

    assert options[0]["canonical_place_id"] == str(google_place_id)
    assert options[0]["provenance"] == {
        "provider": "google_places",
        "provider_id": "ChIJmuseum",
        "recommendation_request_id": str(request_id),
    }
    assert options[1]["canonical_place_id"] == str(web_place_id)
    assert "canonical_place_id" not in options[2]


def test_overture_google_candidates_bind_their_google_identity_alias():
    canonical_place_id, request_id = uuid4(), uuid4()
    places = {("overture_google", "overture:museum"): canonical_place_id}
    _include_external_identities(
        places,
        [
            SimpleNamespace(
                provider="google_places",
                provider_place_id="ChIJmuseum",
                place_id=canonical_place_id,
            )
        ],
    )

    options = _attach_canonical_place_ids(
        [{"place_id": "ChIJmuseum", "source_url": "https://museum.example"}],
        places,
        request_id,
    )

    assert options[0]["canonical_place_id"] == str(canonical_place_id)
    assert options[0]["provenance"]["provider"] == "google_places"
    assert options[0]["provenance"]["provider_id"] == "ChIJmuseum"


def test_replan_plans_preserve_verified_option_place_provenance():
    canonical_place_id, request_id, proposal_id = uuid4(), uuid4(), uuid4()
    plan = _plan_for_stop(
        {
            "title": "Museum",
            "kind": "activity",
            "location": "Paris",
            "source_url": "https://museum.example",
            "place_id": "ChIJmuseum",
            "canonical_place_id": str(canonical_place_id),
            "provenance": {
                "provider": "google_places",
                "provider_id": "ChIJmuseum",
                "recommendation_request_id": str(request_id),
            },
        },
        {"starts_local": "2030-01-02T14:00", "visit_minutes": 60},
        day="2030-01-02",
        draft={"source": "read_only_question"},
        timezone="Europe/Paris",
        proposal_id=str(proposal_id),
    )

    assert plan["provenance"]["canonical_place_id"] == str(canonical_place_id)
    assert plan["provenance"]["provider_id"] == "ChIJmuseum"
    assert plan["provenance"]["recommendation_request_id"] == str(request_id)


@pytest.mark.asyncio
async def test_replan_provenance_verifies_provider_identity_alias():
    tenant_id, user_id, trip_id, request_id, canonical_place_id = (uuid4() for _ in range(5))
    candidate = SimpleNamespace(provider="overture_google", provider_id="overture:museum")
    identity = SimpleNamespace()
    session = SimpleNamespace(scalar=AsyncMock(side_effect=[candidate, identity]))
    plan = PlanCreate(
        title="Museum",
        kind="activity",
        location="Paris",
        place_id="ChIJmuseum",
        timezone="Europe/Paris",
        request_id=uuid4(),
        provenance={
            "schema": "itinerary-replan-provenance.v1",
            "canonical_place_id": str(canonical_place_id),
            "provider": "google_places",
            "provider_id": "ChIJmuseum",
            "recommendation_request_id": str(request_id),
        },
    )

    result = await _verified_canonical_place_id(
        SimpleNamespace(session=session), tenant_id, user_id, trip_id, plan
    )

    assert result == str(canonical_place_id)
    assert session.scalar.await_count == 2
