"""Dataset-independent recommendation experiments."""

from scg.recommendation.engine import (
    CANDIDATE_SAMPLINGS,
    RECOMMENDATION_METHODS,
    RecommendationEngine,
    UserSplit,
    build_candidates,
    temporal_user_splits,
)
from scg.recommendation.evaluation import (
    audit_recommendation_records,
    evaluate_recommendations,
    paired_method_comparisons,
    summarize_recommendation_records,
    training_popularity,
)

__all__ = [
    "CANDIDATE_SAMPLINGS",
    "RECOMMENDATION_METHODS",
    "RecommendationEngine",
    "UserSplit",
    "build_candidates",
    "audit_recommendation_records",
    "evaluate_recommendations",
    "paired_method_comparisons",
    "summarize_recommendation_records",
    "temporal_user_splits",
    "training_popularity",
]
