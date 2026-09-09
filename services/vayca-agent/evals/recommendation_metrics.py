"""Small offline metrics for recommendation and route-aware regressions."""

from __future__ import annotations

from statistics import median

from vayca_agent.recommendation.models import RecommendationResult


def recommendation_metrics(result: RecommendationResult) -> dict[str, float | int]:
    """Measure trust, evidence coverage, and safe fallback behavior."""

    assessments = [
        item.assessment
        for item in result.candidate_evaluations
        if item.assessment is not None
    ]
    trusted = {"PROVEN", "TRUSTED"}
    rejected = sum(not item.passed_filters for item in result.candidate_evaluations)
    return {
        "trusted_result_rate": (
            sum(
                item.assessment is not None and item.assessment.tier.value in trusted
                for item in result.results
            )
            / len(result.results)
            if result.results
            else 0.0
        ),
        "low_confidence_result_rate": (
            sum(
                item.assessment is not None
                and item.assessment.recommendation_confidence < 0.5
                for item in result.results
            )
            / len(result.results)
            if result.results
            else 0.0
        ),
        "no_result_rate": int(not result.results),
        "rejection_rate": rejected / len(result.candidate_evaluations)
        if result.candidate_evaluations
        else 0.0,
        "evidence_coverage_rate": sum(item is not None for item in assessments)
        / len(assessments)
        if assessments
        else 0.0,
        "explanation_coverage_rate": sum(bool(item.reasons) for item in result.results)
        / len(result.results)
        if result.results
        else 0.0,
    }


def route_metrics(result: RecommendationResult) -> dict[str, float | int]:
    """Summarize route and time-window outcomes without provider calls."""

    detours = [
        item.detour_minutes
        for item in result.results
        if item.detour_minutes is not None
    ]
    measured = [item for item in result.results if item.route_fit_score is not None]
    window_rejections = result.filter_reasons.get("itinerary_window", 0)
    return {
        "average_detour_minutes": sum(detours) / len(detours) if detours else 0.0,
        "median_detour_minutes": median(detours) if detours else 0.0,
        "unnecessary_detour_rate": (
            sum(
                item.detour_minutes > 0
                and (item.route_fit_score or 0) < 0.5
                for item in result.results
            )
            / len(result.results)
            if result.results
            else 0.0
        ),
        "route_compatibility_rate": (
            sum(item.route_fit_score >= 0.5 for item in measured) / len(measured)
            if measured
            else 0.0
        ),
        "time_window_violation_rate": (
            window_rejections / result.retrieved_count if result.retrieved_count else 0.0
        ),
        "fixed_commitment_violation_rate": _metadata_rate(
            result, "fixed_commitment_violation"
        ),
        "itinerary_constraint_violation_rate": (
            window_rejections / result.retrieved_count if result.retrieved_count else 0.0
        ),
        "backtracking_distance": sum(
            float(item.place.metadata.get("backtracking_distance_km", 0) or 0)
            for item in result.results
        ),
        "measured_result_count": len(measured),
    }


def _metadata_rate(result: RecommendationResult, key: str) -> float:
    values = [item.place.metadata.get(key) for item in result.results]
    return sum(value is True for value in values) / len(values) if values else 0.0
