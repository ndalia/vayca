"""Small offline metrics for recommendation and route-aware regressions."""

from __future__ import annotations

from statistics import median

from vayca_agent.recommendation.models import RecommendationResult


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
        "route_compatibility_rate": (
            sum(item.route_fit_score >= 0.5 for item in measured) / len(measured)
            if measured
            else 0.0
        ),
        "time_window_violation_rate": (
            window_rejections / result.retrieved_count if result.retrieved_count else 0.0
        ),
        "measured_result_count": len(measured),
    }
