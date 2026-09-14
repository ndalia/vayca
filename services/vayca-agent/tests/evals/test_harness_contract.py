from pathlib import Path

import pytest
from evals.traveler_harness import (
    _await_work_completion,
    case_hash,
    load_traveler_cases,
    validate_traveler_case,
)

_EVALS_DIR = Path(__file__).parents[2] / "evals"


def _stale_initial_state():
    return {
        "seed": "stale_flight_assignment",
        "trip": {
            "name": "St. Louis trip",
            "destination": "STL",
            "starts_on": "2026-09-24",
            "ends_on": "2026-09-28",
        },
        "flight": {
            "external_id": "DL0681",
            "departure_airport": "SFO",
            "arrival_airport": "ATL",
            "departure_date": "2026-10-04",
        },
    }


def test_validate_case_accepts_bounded_initial_state_and_hashes_it():
    fixture = {
        "case_id": "initial-state",
        "title": "seeded case",
        "tags": ["protected"],
        "initial_state": _stale_initial_state(),
        "turns": [{"text": "Plan a new trip to Amsterdam"}],
        "expected": {},
    }

    case = validate_traveler_case(fixture)

    assert case.initial_state == fixture["initial_state"]
    unseeded = {key: value for key, value in fixture.items() if key != "initial_state"}
    assert case_hash(fixture) != case_hash(unseeded)


def test_validate_case_rejects_unbounded_initial_seed_fields():
    fixture = {
        "case_id": "initial-state",
        "title": "seeded case",
        "initial_state": {**_stale_initial_state(), "user_text": "private"},
        "turns": [],
        "expected": {},
    }

    with pytest.raises(ValueError, match="unsupported fields"):
        validate_traveler_case(fixture)


def test_protected_and_holdout_families_are_explicit_and_disjoint():
    protected = load_traveler_cases(_EVALS_DIR / "traveler_golden.json")
    holdout = load_traveler_cases(_EVALS_DIR / "traveler_holdout.json")

    def family(case):
        tags = [tag for tag in case.tags if tag.startswith("family:")]
        assert len(tags) == 1
        return tags[0]

    protected_families = {family(case) for case in protected}
    holdout_families = {family(case) for case in holdout}

    assert protected_families == {"family:trip-creation-date-reply"}
    assert holdout_families == {"family:personal-memory", "family:creation-cancellation"}
    assert protected_families.isdisjoint(holdout_families)


@pytest.mark.asyncio
async def test_claim_race_waits_for_completion_and_deadline_is_blocked():
    class PollingLab:
        def __init__(self, statuses):
            self.statuses = iter(statuses)

        async def job(self, _session_id, _work_id):
            return {"status": next(self.statuses)}

    status, timed_out, error = await _await_work_completion(
        PollingLab(["running", "completed"]), None, None, "running", deadline_seconds=0.3
    )
    assert (status, timed_out, error) == ("completed", False, None)

    status, timed_out, error = await _await_work_completion(
        PollingLab(["running"]), None, None, "claim_conflict", deadline_seconds=0
    )
    assert status == "blocked"
    assert timed_out is True
    assert error is None
