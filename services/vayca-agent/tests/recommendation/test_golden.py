import json
from pathlib import Path
from uuid import uuid4

import pytest

from vayca_agent.recommendation import (
    Place,
    RecommendationRequest,
    StaticPlaceProvider,
    TripContext,
    default_engine,
    default_pack_loader,
)

CASES = json.loads(
    (Path(__file__).resolve().parents[2] / "evals" / "recommendation_golden.json").read_text()
)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["case_id"])
async def test_recommendation_golden_case(case):
    places = [
        Place(
            id=item["name"],
            provider="google_places",
            provider_id=item["name"],
            entity_type="restaurant",
            name=item["name"],
            address="1 Main St",
            categories=["restaurant"],
            rating=item.get("rating"),
            review_count=item.get("review_count"),
            metadata={
                "business_status": item.get("status", "OPERATIONAL"),
                "existence_confidence": 0.95,
            },
        )
        for item in case["places"]
    ]
    result = await default_engine().recommend(
        StaticPlaceProvider(places),
        RecommendationRequest(
            request_id=uuid4(),
            entity_type="restaurant",
            query=case["query"],
            context=TripContext(destination="Seattle"),
            limit=3,
        ),
        default_pack_loader().load("restaurants"),
    )

    names = [item.place.name for item in result.results]
    if case["expected_top"] is None:
        assert names == []
    else:
        assert names[0] == case["expected_top"]
    assert not set(names).intersection(case["expected_excluded"])
