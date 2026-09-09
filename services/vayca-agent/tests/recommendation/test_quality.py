from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from vayca_agent.recommendation import (
    Place,
    PlaceResolver,
    RecommendationIntent,
    RecommendationPolicy,
    RecommendationRequest,
    StaticPlaceProvider,
    TripContext,
    default_engine,
    default_pack_loader,
)
from vayca_agent.recommendation.quality import assess_place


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
async def test_expired_evidence_is_not_recommendable():
    request = RecommendationRequest(
        entity_type="restaurant",
        query="dinner",
        context=TripContext(destination="Seattle"),
        limit=1,
    )
    expired = place("Stale", rating=4.9, reviews=900).model_copy(
        update={
            "metadata": {
                "business_status": "OPERATIONAL",
                "evidence_expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
            }
        }
    )
    result = await default_engine().recommend(
        StaticPlaceProvider([expired]), request, default_pack_loader().load("restaurants")
    )
    assert result.results == []
    assert result.filter_reasons["stale_evidence"] == 1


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


def test_quality_policy_supports_category_thresholds_without_losing_a_floor():
    candidate = place("Small Cafe", rating=4.8, reviews=5)
    candidate = candidate.model_copy(update={"entity_type": "cafe"})
    policy = RecommendationPolicy(
        id="test",
        version=1,
        min_proven_confidence=0.72,
        min_proven_quality=0.68,
        min_trusted_confidence=0.56,
        min_trusted_quality=0.58,
        min_discovery_confidence=0.35,
        min_reviews_for_trusted=10,
        min_reviews_for_proven=50,
        threshold_overrides={"cafe": {"min_reviews_for_proven": 1}},
    )

    assessment = assess_place(candidate, [candidate], policy=policy)

    assert assessment.tier.value != "PROVEN"
    assert assessment.recommendation_confidence != assessment.global_quality_score


def test_quality_policy_rejects_non_positive_weights():
    with pytest.raises(ValidationError, match="quality_weights"):
        RecommendationPolicy(
            id="invalid",
            version=1,
            min_proven_confidence=0.7,
            min_proven_quality=0.7,
            min_trusted_confidence=0.5,
            min_trusted_quality=0.5,
            min_discovery_confidence=0.3,
            quality_weights={"quality": 0},
        )


@pytest.mark.asyncio
async def test_diversification_prefers_distinct_cuisines_within_quality_floor():
    request = RecommendationRequest(
        entity_type="restaurant",
        query="dinner",
        context=TripContext(destination="Seattle"),
        limit=2,
    )
    first = place("Italian One", rating=4.9, reviews=1200).model_copy(
        update={"cuisines": ["Italian"]}
    )
    second = place("Italian Two", rating=4.89, reviews=1100).model_copy(
        update={"cuisines": ["Italian"]}
    )
    third = place("Japanese One", rating=4.8, reviews=900).model_copy(
        update={"cuisines": ["Japanese"]}
    )
    result = await default_engine().recommend(
        StaticPlaceProvider([first, second, third]),
        request,
        default_pack_loader().load("restaurants"),
    )

    assert [item.place.name for item in result.results] == ["Italian One", "Japanese One"]
