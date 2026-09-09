import pytest
from evals.recommendation_eval import run_golden_cases


@pytest.mark.asyncio
async def test_recommendation_golden_cases_pass():
    reports = await run_golden_cases()
    assert reports
    assert all(report["passed"] for report in reports)
