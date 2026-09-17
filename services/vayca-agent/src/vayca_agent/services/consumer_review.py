"""Review-only itinerary observations for the synthetic consumer workflow."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def review_itinerary(session_view: Mapping[str, Any]) -> dict[str, Any]:
    """Return bounded suggestions without changing the stored trip or itinerary."""

    final_state = session_view.get("final_state")
    final_state = final_state if isinstance(final_state, Mapping) else {}
    itinerary = final_state.get("itinerary")
    suggestions: list[dict[str, Any]] = []

    if not isinstance(itinerary, Mapping):
        suggestions.append(
            {
                "title": "Finish the itinerary before reviewing it",
                "suggestion": (
                    "Continue the synthetic conversation until a draft itinerary is available."
                ),
                "evidence": "final_state.itinerary is empty",
            }
        )
        return {
            "status": "unavailable",
            "source": "deterministic_consumer_review",
            "review_only": True,
            "suggestions": suggestions,
            "limitations": [
                (
                    "This baseline review checks durable itinerary evidence; it does not claim "
                    "that missing provider data is safe."
                )
            ],
        }

    days = itinerary.get("days")
    if not isinstance(days, list):
        days = []
    for day in days:
        if not isinstance(day, Mapping):
            continue
        date = day.get("date") or "one day"
        schedule = day.get("schedule")
        if not schedule:
            suggestions.append(
                {
                    "title": f"Check the open day on {date}",
                    "suggestion": (
                        "Add or explicitly preserve a low-commitment plan so the traveler knows "
                        "how to use the day."
                    ),
                    "evidence": f"days[{date}].schedule is empty",
                }
            )
        for warning in day.get("warnings") or []:
            suggestions.append(
                {
                    "title": f"Verify the plan on {date}",
                    "suggestion": (
                        "Confirm the warning's opening-hours, transit, or availability "
                        "assumption before presenting this as ready."
                    ),
                    "evidence": str(warning),
                }
            )
        if day.get("unfilled_stops"):
            suggestions.append(
                {
                    "title": f"Review the gaps on {date}",
                    "suggestion": (
                        "Offer a nearby optional stop or clearly label the time as free time; "
                        "do not silently fill it."
                    ),
                    "evidence": f"days[{date}].unfilled_stops is non-empty",
                }
            )

    if itinerary.get("unfulfilled_must_see"):
        suggestions.append(
            {
                "title": "Call out the unmet must-see items",
                "suggestion": (
                    "Tell the traveler which requested items remain unfulfilled and why before "
                    "they approve the draft."
                ),
                "evidence": "itinerary.unfulfilled_must_see is non-empty",
            }
        )
    if itinerary.get("intercity_transfers"):
        suggestions.append(
            {
                "title": "Make intercity transfers explicit",
                "suggestion": (
                    "Show the transfer time, departure point, and buffer as part of the day "
                    "rather than leaving the traveler to infer it."
                ),
                "evidence": "itinerary.intercity_transfers is non-empty",
            }
        )
    if itinerary.get("notice"):
        suggestions.append(
            {
                "title": "Keep the availability caveat visible",
                "suggestion": (
                    "Preserve the itinerary notice and ask the traveler to verify real-time "
                    "availability where required."
                ),
                "evidence": str(itinerary["notice"]),
            }
        )

    return {
        "status": "ready",
        "source": "deterministic_consumer_review",
        "review_only": True,
        "suggestions": suggestions,
        "limitations": [
            (
                "This is a baseline evidence check. Luna Max should add a separate qualitative "
                "consumer review; neither review may mutate the itinerary."
            )
        ],
    }
