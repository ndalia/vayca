"""Non-checkpoint value types exchanged across graph dependency seams."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

Primitive = str | int | float | bool | None


@dataclass(frozen=True, slots=True)
class GraphRequest:
    """Bounded request identity and input supplied to dependency callbacks."""

    request_id: str
    tenant_id: str
    user_id: str | None = None
    conversation_id: str | None = None
    trip_id: str | None = None
    event_id: str | None = None
    message_id: str | None = None
    external_event_id: str | None = None
    entrypoint: str = "message"
    intent: str | None = None
    text: str = ""
    event_type: str | None = None
    payload: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ContextSnapshot:
    """IDs and bounded flags loaded from canonical repositories."""

    relevant_item_ids: tuple[str, ...] = ()
    affected_item_ids: tuple[str, ...] = ()
    context_found: bool = True


@dataclass(frozen=True, slots=True)
class DisruptionAnalysis:
    """Deterministic impact analysis output; canonical items stay out of state."""

    actionable: bool
    summary: str
    affected_item_ids: tuple[str, ...] = ()
    severity: str = "none"


@dataclass(frozen=True, slots=True)
class ActionView:
    """The bounded fields needed for policy and an approval prompt."""

    action_id: str
    title: str
    description: str
    action_type: str = "update_trip_item"
    target_item_id: str | None = None
    requires_approval: bool = True
    idempotency_key: str = ""


@dataclass(frozen=True, slots=True)
class PolicyOutcome:
    """Typed policy result returned before any execution callback."""

    decision: str
    reason: str
    approval_action_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    """Result of one idempotent action execution."""

    status: str
    execution_id: str | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class VerificationOutcome:
    """Result of checking the canonical effect after execution."""

    verified: bool
    detail: str = ""
