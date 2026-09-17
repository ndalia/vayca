"""Review-only itinerary observations for the synthetic consumer workflow."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

CONSUMER_REVIEW_MODEL = "gpt-5.6-luna"
CONSUMER_REVIEW_SOURCE = "authenticated_luna_max_submission"


def itinerary_fingerprint(session_view: Mapping[str, Any]) -> str:
    """Return a stable identity for the itinerary a review is allowed to inspect."""

    final_state = session_view.get("final_state")
    final_state = final_state if isinstance(final_state, Mapping) else {}
    itinerary = final_state.get("itinerary")
    canonical = itinerary if isinstance(itinerary, Mapping) else None
    encoded = json.dumps(
        {
            "active_trip_id": final_state.get("active_trip_id"),
            "destination": final_state.get("destination"),
            "starts_on": final_state.get("starts_on"),
            "ends_on": final_state.get("ends_on"),
            "itinerary_revision": final_state.get("itinerary_revision"),
            "itinerary_draft_id": final_state.get("itinerary_draft_id"),
            "itinerary_version": final_state.get("itinerary_version"),
            "itinerary": canonical,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def review_payload_digest(review: Mapping[str, Any]) -> str:
    """Hash the immutable result fields used for idempotent review replay."""

    encoded = json.dumps(
        {
            key: review.get(key)
            for key in (
                "itinerary_fingerprint",
                "model",
                "status",
                "summary",
                "suggestions",
                "reason",
            )
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def review_itinerary(session_view: Mapping[str, Any]) -> dict[str, Any]:
    """Return bounded suggestions without changing the stored trip or itinerary."""

    fingerprint = itinerary_fingerprint(session_view)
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
            "itinerary_fingerprint": fingerprint,
            "suggestions": suggestions,
            "limitations": [
                (
                    "This baseline review checks durable itinerary evidence; it does not claim "
                    "that missing provider data is safe. A scheduled Luna Max review is shown "
                    "separately until it is recorded."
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
        "itinerary_fingerprint": fingerprint,
        "suggestions": suggestions,
        "limitations": [
            (
                "This is a baseline evidence check. A scheduled Luna Max review is shown "
                "separately when recorded; neither review may mutate the itinerary."
            )
        ],
    }


def build_consumer_review(
    session_view: Mapping[str, Any], stored_luna_review: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Combine the deterministic baseline with a matching, persisted Luna result."""

    baseline = review_itinerary(session_view)
    fingerprint = str(baseline["itinerary_fingerprint"])
    stored = stored_luna_review if isinstance(stored_luna_review, Mapping) else None
    stored_status = str(stored.get("status") or "") if stored else ""
    stored_fingerprint = str(stored.get("itinerary_fingerprint") or "") if stored else ""
    if stored is None:
        luna = {
            "status": "unavailable",
            "source": CONSUMER_REVIEW_SOURCE,
            "model": CONSUMER_REVIEW_MODEL,
            "review_only": True,
            "itinerary_fingerprint": fingerprint,
            "reason": "not_submitted",
            "suggestions": [],
        }
    elif stored_fingerprint != fingerprint:
        luna = {
            "status": "unavailable",
            "source": CONSUMER_REVIEW_SOURCE,
            "model": CONSUMER_REVIEW_MODEL,
            "review_only": True,
            "itinerary_fingerprint": fingerprint,
            "reason": "itinerary_changed",
            "suggestions": [],
        }
    elif stored_status in {"ready", "blocked", "unavailable"}:
        luna = dict(stored)
    else:
        luna = {
            "status": "unavailable",
            "source": CONSUMER_REVIEW_SOURCE,
            "model": CONSUMER_REVIEW_MODEL,
            "review_only": True,
            "itinerary_fingerprint": fingerprint,
            "reason": "invalid_record",
            "suggestions": [],
        }

    result = dict(baseline)
    result["luna"] = luna
    if luna["status"] == "ready":
        result["source"] = "deterministic_consumer_review+luna_max"
        result["suggestions"] = [
            *baseline["suggestions"],
            *(
                list(luna.get("suggestions") or [])
                if isinstance(luna.get("suggestions"), list)
                else []
            ),
        ]
        result["limitations"] = [
            "Luna Max suggestions are advisory and evidence-linked; "
            "they never change the itinerary."
        ]
    return result
