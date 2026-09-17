"""Checked-in, synthetic fixtures used to replay redacted agent failures."""

from __future__ import annotations

import json
from pathlib import Path

from .traveler_harness import TravelerCase, validate_traveler_case

_FIXTURE_PATH = Path(__file__).with_name("failure_fixtures.json")


def load_failure_fixtures(path: Path = _FIXTURE_PATH) -> tuple[TravelerCase, ...]:
    values = json.loads(path.read_text())
    if not isinstance(values, list):
        raise ValueError("failure fixture catalog must be a list")
    cases = tuple(validate_traveler_case(value) for value in values)
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("failure fixture case IDs must be unique")
    return cases


def failure_fixture(case_id: str) -> TravelerCase:
    for case in load_failure_fixtures():
        if case.case_id == case_id:
            return case
    raise KeyError(case_id)


__all__ = ["failure_fixture", "load_failure_fixtures"]
