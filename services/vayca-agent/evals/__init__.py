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

__all__ = [
    "EvalCase",
    "EvalCheck",
    "EvalReport",
    "FailureCategory",
    "RegressionCase",
    "aggregate_reports",
    "classify_failure",
    "evaluate_case",
    "mine_failures",
    "replay_case",
    "replay_cases",
]
