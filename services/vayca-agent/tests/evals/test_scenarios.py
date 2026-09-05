from __future__ import annotations

from evals.run import run
from evals.scenarios import SCENARIOS


def test_evaluation_catalog_has_eight_structural_cases() -> None:
    assert len(SCENARIOS) == 8
    assert len({scenario.scenario_id for scenario in SCENARIOS}) == 8
    assert all(scenario.expected for scenario in SCENARIOS)


async def test_all_evaluation_cases_execute_and_pass() -> None:
    results = await run()

    assert len(results) == 8
    assert all(result.passed for result in results), results
