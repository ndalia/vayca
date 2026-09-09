"""Offline golden/adversarial checks for the trusted recommendation pipeline."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from vayca_agent.recommendation import (
    Place,
    RecommendationRequest,
    StaticPlaceProvider,
    TripContext,
    default_engine,
    default_pack_loader,
)
from vayca_agent.recommendation.models import RecommendationResult

_GOLDEN_PATH = Path(__file__).with_name("recommendation_golden.json")


def load_golden_cases(path: Path = _GOLDEN_PATH) -> tuple[dict[str, Any], ...]:
    values = json.loads(path.read_text())
    if not isinstance(values, list):
        raise ValueError("recommendation golden set must be a list")
    return tuple(value for value in values if isinstance(value, dict))


async def evaluate_case(case: dict[str, Any]) -> tuple[RecommendationResult, dict[str, Any]]:
    places = [
        Place(
            id=str(item["name"]),
            provider="google_places",
            provider_id=str(item["name"]),
            entity_type="restaurant",
            name=str(item["name"]),
            address="1 Main St",
            categories=["restaurant"],
            rating=item.get("rating"),
            review_count=item.get("review_count"),
            metadata={
                "business_status": item.get("status", "OPERATIONAL"),
                "existence_confidence": 0.95,
            },
        )
        for item in case.get("places", [])
        if isinstance(item, dict) and item.get("name")
    ]
    result = await default_engine().recommend(
        StaticPlaceProvider(places),
        RecommendationRequest(
            entity_type="restaurant",
            query=str(case.get("query", "dinner")),
            context=TripContext(destination="Seattle"),
            limit=min(5, max(1, len(places))),
        ),
        default_pack_loader().load("restaurants"),
    )
    names = [item.place.name for item in result.results]
    expected_top = case.get("expected_top")
    expected_excluded = set(case.get("expected_excluded", []))
    checks = {
        "expected_top": expected_top is None or bool(names and names[0] == expected_top),
        "excluded": expected_excluded.isdisjoint(names),
        "no_weak_padding": len(names) <= len(places),
    }
    return result, checks


async def run_golden_cases(path: Path = _GOLDEN_PATH) -> tuple[dict[str, Any], ...]:
    reports = []
    for case in load_golden_cases(path):
        result, checks = await evaluate_case(case)
        reports.append(
            {
                "case_id": case.get("case_id", "unknown"),
                "passed": all(checks.values()),
                "checks": checks,
                "returned": [item.place.name for item in result.results],
            }
        )
    return tuple(reports)


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run_golden_cases()), indent=2))
