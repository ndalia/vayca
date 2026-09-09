from uuid import uuid4

import pytest

from vayca_agent.recommendation import (
    Place,
    PlaceResolver,
    RecommendationIntent,
    RecommendationRequest,
    StaticPlaceProvider,
    TripContext,
    default_engine,
    default_pack_loader,
)


def place(name, *, rating, reviews, status="OPERATIONAL", provider_id=None):
    return Place(
        id=provider_id or name.casefold().replace(" ", "-"),
        provider="google_places",
        provider_id=provider_id or name,
        entity_type="restaurant",
        name=name,
        address="1 Main St, Seattle",
        latitude=47.6,
        longitude=-122.3,
        categories=["restaurant"],
        website=f"https://maps.google.com/{name.casefold().replace(' ', '-')}",
        rating=rating,
        review_count=reviews,
        metadata={
            "business_status": status,
            "existence_confidence": 0.95,
            "evidence_source_count": 1,
        },
    )


@pytest.mark.asyncio
async def test_cold_start_prefers_established_evidence_over_tiny_perfect_rating():
    request = RecommendationRequest(
        request_id=uuid4(),
        user_id=uuid4(),
        entity_type="restaurant",
        query="Italian dinner",
        intent=RecommendationIntent(raw_query="Italian dinner"),
        context=TripContext(destination="Seattle"),
        limit=2,
    )
    result = await default_engine().recommend(
        StaticPlaceProvider(
            [
                place("Perfect Eight", rating=5.0, reviews=8),
                place("Established Four Seven", rating=4.7, reviews=3200),
            ]
        ),
        request,
        default_pack_loader().load("restaurants"),
    )

    assert result.results[0].place.name == "Established Four Seven"
    assert result.results[0].assessment.tier.value == "PROVEN"
    assert (
        next(
            item.assessment
            for item in result.candidate_evaluations
            if item.place.name == "Perfect Eight"
        ).tier.value
        == "DISCOVERY"
    )


@pytest.mark.asyncio
async def test_closed_places_and_weak_evidence_are_not_padded_into_safe_results():
    request = RecommendationRequest(
        user_id=uuid4(),
        entity_type="restaurant",
        query="dinner",
        context=TripContext(destination="Seattle"),
        limit=3,
    )
    result = await default_engine().recommend(
        StaticPlaceProvider(
            [
                place("Closed", rating=4.9, reviews=2000, status="CLOSED_PERMANENTLY"),
                place("Tiny", rating=5.0, reviews=1),
                place("Reliable", rating=4.6, reviews=900),
            ]
        ),
        request,
        default_pack_loader().load("restaurants"),
    )

    assert [item.place.name for item in result.results] == ["Reliable"]
    assert result.returned_count == 1
    assert result.filter_reasons["closed_permanently"] == 1


@pytest.mark.asyncio
async def test_cross_provider_identity_is_not_returned_twice():
    request = RecommendationRequest(
        entity_type="restaurant",
        query="dinner",
        context=TripContext(destination="Seattle"),
        limit=3,
    )
    first = place("Canonical Cafe", rating=4.6, reviews=900, provider_id="overture-1")
    second = first.model_copy(
        update={
            "provider": "google_places",
            "provider_id": "ChIJ-cafe",
        }
    )
    result = await default_engine().recommend(
        StaticPlaceProvider([first, second]),
        request,
        default_pack_loader().load("restaurants"),
    )

    assert [item.place.name for item in result.results] == ["Canonical Cafe"]
    assert result.filter_reasons["duplicate_canonical"] == 1


def test_place_resolver_exposes_ambiguous_matches_without_merging():
    incoming = place("Cafe Roma", rating=None, reviews=0, provider_id="incoming")
    first = place("Cafe Roma", rating=4.5, reviews=100, provider_id="first")
    second = place("Cafe Roma", rating=4.5, reviews=100, provider_id="second")
    matches = PlaceResolver().candidates(incoming, [first, second])

    assert len(matches) == 2
    assert matches[0].match.ambiguous
    assert "name" in matches[0].match.matched_signals
