"""Concise, evidence-shaped messages for itinerary changes."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .impact_analysis import ImpactStatus, ItemImpact


class MessagingFormatter:
    """Format one stable message with changed, affected, and approval lines."""

    def format(
        self,
        *,
        changed: Any,
        affected: Iterable[Any] = (),
        recommendations: Sequence[str] = (),
        approval_required: bool = False,
        approval_reason: str | None = None,
    ) -> str:
        changed_text = _label(changed)
        items = list(affected)
        affected_text = "; ".join(_impact_label(item) for item in items) or "No dependent items."
        recommendation_text = (
            "; ".join(str(item).strip() for item in recommendations if str(item).strip())
            or "Continue with the current itinerary."
        )
        if approval_required:
            approval_text = "Approval: needed before making changes"
            if approval_reason and approval_reason.strip():
                approval_text += f" ({approval_reason.strip()})"
            approval_text += "."
        else:
            approval_text = "Approval: not required."
        return "\n".join(
            (
                f"Changed: {changed_text}.",
                f"Affected: {affected_text}",
                f"Recommendation: {recommendation_text}.",
                approval_text,
            )
        )

    format_change = format

    def format_analysis(
        self,
        changed: Any,
        impacts: Iterable[ItemImpact],
        *,
        recommendations: Sequence[str] = (),
        approval_required: bool = False,
        approval_reason: str | None = None,
    ) -> str:
        return self.format(
            changed=changed,
            affected=impacts,
            recommendations=recommendations,
            approval_required=approval_required,
            approval_reason=approval_reason,
        )


def _label(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        title = value.get("title") or value.get("name") or value.get("id")
        return str(title or "the itinerary")
    title = getattr(value, "title", None) or getattr(value, "name", None)
    return str(title or value or "the itinerary")


def _impact_label(value: Any) -> str:
    if isinstance(value, ItemImpact):
        status = value.status.label
        return f"{value.title} — {status} ({value.reason})"
    if isinstance(value, Mapping):
        title = value.get("title") or value.get("name") or value.get("item_id")
        status = value.get("status") or value.get("risk_level") or "affected"
        status_text = getattr(status, "label", getattr(status, "value", status))
        return f"{title} — {status_text}"
    return str(value)


def recommendations_for(impacts: Iterable[ItemImpact]) -> tuple[str, ...]:
    """Return deterministic next steps for the affected impact statuses."""

    result: list[str] = []
    for impact in impacts:
        if impact.status is ImpactStatus.IMPOSSIBLE:
            result.append(f"Move or replace {impact.title}")
        elif impact.status is ImpactStatus.HIGH_RISK:
            result.append(f"Confirm {impact.title}")
    return tuple(result)


MessageFormatter = MessagingFormatter


__all__ = ["MessageFormatter", "MessagingFormatter", "recommendations_for"]
