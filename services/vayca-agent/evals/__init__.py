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
    TurnObservation,
    load_traveler_cases,
    replay_traveler_case,
    replay_traveler_cases,
)
from .traveler_quality import (
    EvidenceSpan,
    PairwiseResult,
    QualityJudgeResult,
    QualityScores,
    blind_pairwise,
    hard_checks,
    judge_quality,
    quality_gate,
)

__all__ = [
    "EvalCase",
    "EvalCheck",
    "EvalReport",
    "FailureCategory",
    "RegressionCase",
    "TravelerCase",
    "TravelerReport",
    "TurnObservation",
    "EvidenceSpan",
    "PairwiseResult",
    "QualityJudgeResult",
    "QualityScores",
    "aggregate_reports",
    "classify_failure",
    "evaluate_case",
    "mine_failures",
    "replay_case",
    "replay_cases",
    "load_traveler_cases",
    "replay_traveler_case",
    "replay_traveler_cases",
    "blind_pairwise",
    "hard_checks",
    "judge_quality",
    "quality_gate",
]
