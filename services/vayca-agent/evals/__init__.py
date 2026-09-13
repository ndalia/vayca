"""CLI-first deterministic evaluation scenarios for the VAYCA agent."""

from .conversation import replay_case, replay_cases
from .framework import (
    EvalCase,
    EvalCheck,
    EvalReport,
    FailureCategory,
    aggregate_reports,
    classify_failure,
    evaluate_case,
    mine_failures,
)
from .regression import RegressionCase
from .traveler_harness import (
    TravelerCase,
    TravelerReport,
    load_traveler_cases,
    replay_traveler_case,
    replay_traveler_cases,
)

__all__ = [
    "EvalCase",
    "EvalCheck",
    "EvalReport",
    "FailureCategory",
    "RegressionCase",
    "TravelerCase",
    "TravelerReport",
    "aggregate_reports",
    "classify_failure",
    "evaluate_case",
    "mine_failures",
    "replay_case",
    "replay_cases",
    "load_traveler_cases",
    "replay_traveler_case",
    "replay_traveler_cases",
]
