from datetime import UTC, datetime

import pytest

from vayca_agent.places.enrichment import (
    EnrichmentPolicy,
    EnrichmentRequest,
    GoogleFieldProvider,
    enrich_finalists,
    normalize_provider_result,
    plan_enrichment,
)


def _candidate(identifier: str, provider_id: str, *, known_hours: bool = False):
    return {
        "id": identifier,
        "vayca_place_id": identifier,
        "provider": "google_places",
        "provider_id": provider_id,
        "facts": {
            "opening_hours": {"known": True} if known_hours else {"known": False},
        },
    }


def test_plan_requests_only_missing_fields_for_bounded_finalists():
    policy = EnrichmentPolicy(
        enabled=True,
        max_calls=1,
        max_cost=0.02,
        cost_per_call=0.02,
        finalist_limit=2,
    )
    plan = plan_enrichment(
        [_candidate("p1", "g1"), _candidate("p2", "g2", known_hours=True)],
        ["opening_hours", "price_level"],
        policy,
    )

    assert len(plan.requests) == 1
    assert plan.requests[0].provider == "google_places"
    assert plan.requests[0].provider_place_id == "g1"
    assert plan.requests[0].fields == ["regularOpeningHours", "priceLevel"]
    assert plan.skipped_candidate_ids == ["p2"]


def test_provider_result_drops_unrequested_fields_and_keeps_request_only_provenance():
    request = EnrichmentRequest(
        candidate_id="p1",
        place_id="p1",
        provider="google_places",
        provider_place_id="g1",
        fact_types=["price_level"],
        fields=["priceLevel"],
    )
    result = normalize_provider_result(
        request,
        {"priceLevel": "PRICE_LEVEL_MODERATE", "rating": 5, "websiteUri": "https://example.test"},
        now=datetime(2026, 9, 9, tzinfo=UTC),
    )

    assert [item.fact_type for item in result.observations] == ["price_level"]
    assert result.observations[0].value == 2
    assert result.request_only is True
    assert "websiteUri" not in result.model_dump(mode="json")


@pytest.mark.asyncio
async def test_enrichment_failure_is_recorded_per_call_and_does_not_abort_other_finalists():
    policy = EnrichmentPolicy(
        enabled=True,
        max_calls=2,
        max_cost=0.02,
        cost_per_call=0.01,
        finalist_limit=2,
    )
    calls = []

    async def provider(request):
        calls.append(request.candidate_id)
        if request.candidate_id == "p1":
            raise RuntimeError("temporary provider failure")
        return {"priceLevel": "PRICE_LEVEL_INEXPENSIVE"}

    plan, results = await enrich_finalists(
        [_candidate("p1", "g1"), _candidate("p2", "g2")],
        ["price_level"],
        provider,
        policy=policy,
    )

    assert calls == ["p1", "p2"]
    assert plan.attempted_calls == 2
    assert plan.failed_calls == 1
    assert plan.failure_reasons == {"p1": "RuntimeError"}
    assert [item.candidate_id for item in results] == ["p2"]


@pytest.mark.asyncio
async def test_google_provider_sends_exact_field_mask_without_cache():
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"priceLevel": "PRICE_LEVEL_MODERATE"}

    class Client:
        def __init__(self):
            self.calls = []

        async def get(self, url, *, headers):
            self.calls.append((url, headers))
            return Response()

    client = Client()
    provider = GoogleFieldProvider("secret", client=client)
    request = EnrichmentRequest(
        candidate_id="p1",
        place_id="p1",
        provider="google_places",
        provider_place_id="places/ChIJ-test",
        fact_types=["price_level"],
        fields=["priceLevel"],
    )

    result = await provider.enrich(request)

    assert client.calls == [
        (
            "https://places.googleapis.com/v1/places/ChIJ-test",
            {"X-Goog-Api-Key": "secret", "X-Goog-FieldMask": "priceLevel"},
        )
    ]
    assert result == {"priceLevel": "PRICE_LEVEL_MODERATE"}
    await provider.aclose()
