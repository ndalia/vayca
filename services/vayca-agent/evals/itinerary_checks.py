"""Evaluate sourced itinerary visits using the existing production validator."""

import math
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from vayca_agent.places.constraints import BudgetPlan, Visit, validate_itinerary


class TravelConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_walking_minutes: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    dietary_requirements: list[str] = Field(default_factory=list, max_length=20)
    excluded_place_ids: list[str] = Field(default_factory=list, max_length=100)


def evaluate_itinerary(
    visits: Sequence[Visit],
    constraints: TravelConstraints,
    *,
    budget: BudgetPlan | None = None,
) -> dict:
    """Missing evidence fails closed; no judge can override these hard checks.

    Walking is per visit (approach plus activity), in minutes. Dietary evidence
    is a list of verified attributes on dining visits, not an inference from names.
    """
    validation = validate_itinerary(visits, budget=budget)
    failures = [
        violation.model_dump(mode="json") for violation in validation.violations if violation.hard
    ]
    if not visits:
        failures.append({"code": "EMPTY_ITINERARY", "place_id": None})
    for visit in visits:
        codes = []
        if visit.place_id in constraints.excluded_place_ids:
            codes.append("EXCLUDED_PLACE")
        if constraints.max_walking_minutes is not None:
            walking = visit.metadata.get("walking_minutes")
            if (
                not isinstance(walking, (int, float))
                or isinstance(walking, bool)
                or not math.isfinite(walking)
                or walking < 0
            ):
                codes.append("UNKNOWN_WALKING")
            elif walking > constraints.max_walking_minutes:
                codes.append("WALKING_LIMIT")
        if constraints.dietary_requirements and visit.category == "dining":
            attributes = visit.metadata.get("verified_dietary_attributes")
            if not isinstance(attributes, list) or not all(
                isinstance(value, str) for value in attributes
            ):
                codes.append("UNKNOWN_DIETARY_ATTRIBUTES")
            elif not set(constraints.dietary_requirements).issubset(attributes):
                codes.append("DIETARY_CONSTRAINT")
        failures.extend({"code": code, "place_id": visit.place_id} for code in codes)
    return {
        "hard_constraint_pass": not failures,
        "score": 0.0 if failures else 1.0,
        "deterministic_metrics": {"hard_failure_count": len(failures), "visit_count": len(visits)},
        "violations": failures,
        "textual_feedback": "; ".join(
            f"{row['code']}: {row.get('place_id') or 'itinerary'}" for row in failures
        )
        or "All sourced itinerary constraints passed.",
    }
