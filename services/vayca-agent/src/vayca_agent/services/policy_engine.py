"""Small, typed, deterministic travel-policy evaluator."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from vayca_agent.domain.enums import ActionType, PolicyDecisionType
from vayca_agent.domain.policy import PolicyContext, PolicyDecision, PolicyResult


class PolicyEngine:
    """Apply the MVP safety rules before an action reaches an executor."""

    def evaluate(
        self,
        action: Any,
        *,
        policy: Any | None = None,
        context: PolicyContext | None = None,
        has_human_approval: bool | None = None,
    ) -> PolicyResult:
        """Return an allow, approval, or deny decision without side effects.

        ``policy`` may be a ``TravelPolicy`` row, a ``PolicyResult``-style
        object, or a plain rules mapping.  A no-charge restaurant move is
        never auto-allowed unless its policy flag is explicitly ``True``.
        """

        action_id = _action_id(action)
        action_type = _action_type(action)
        parameters = _parameters(action)
        approved = (
            has_human_approval
            if has_human_approval is not None
            else bool(context and context.has_human_approval)
        )
        decision = PolicyDecisionType.REQUIRE_APPROVAL
        rule_id = "default.require_approval"
        reason = "Actions are held for human approval unless an explicit safe rule applies."

        if _truthy(parameters.get("policy_denied")):
            decision = PolicyDecisionType.DENY
            rule_id = "explicit.deny"
            reason = "This action was explicitly denied by travel policy."
        elif _is_paid(parameters):
            rule_id = "safety.paid_action"
            reason = "Paid actions require human approval before execution."
        elif action_type in {ActionType.RESCHEDULE_FLIGHT.value, "flight_change", "change_flight"}:
            rule_id = "safety.flight_change"
            reason = "Flight changes require human approval before execution."
        elif action_type == ActionType.CANCEL_RESERVATION.value or "cancel" in action_type:
            rule_id = "safety.cancellation"
            reason = "Cancellations require human approval before execution."
        elif _is_informational(action_type, parameters):
            decision = PolicyDecisionType.ALLOW
            rule_id = "safe.informational_notification"
            reason = "Informational notifications do not change a reservation."
        elif _is_no_charge_restaurant_move(action, action_type, parameters):
            if _policy_allows_restaurant_move(policy):
                decision = PolicyDecisionType.ALLOW
                rule_id = "policy.no_charge_restaurant_move"
                reason = (
                    "The active policy explicitly permits a simulated no-charge restaurant move."
                )
            else:
                rule_id = "safety.restaurant_move_approval"
                reason = "A no-charge restaurant move requires an explicit policy allowance."
        elif not _requires_approval(action):
            decision = PolicyDecisionType.ALLOW
            rule_id = "action.declared_safe"
            reason = "The action is marked as not requiring approval."

        if approved and decision is not PolicyDecisionType.DENY:
            decision = PolicyDecisionType.ALLOW
            rule_id = "human.approval"
            reason = "Human approval has been recorded for this action."

        proposed_action_id = _as_uuid(action_id)
        policy_decision = PolicyDecision(
            proposed_action_id=proposed_action_id,
            decision=decision,
            reason=reason,
            rule_id=rule_id,
        )
        return PolicyResult(decision=policy_decision, explanation=reason)

    check = evaluate
    evaluate_action = evaluate


def _action_value(action: Any, name: str, default: Any = None) -> Any:
    if isinstance(action, Mapping):
        return action.get(name, default)
    return getattr(action, name, default)


def _action_id(action: Any) -> Any:
    return _action_value(action, "id", _action_value(action, "action_id", "unknown-action"))


def _action_type(action: Any) -> str:
    value = _action_value(action, "action_type", ActionType.UPDATE_TRIP_ITEM.value)
    return str(getattr(value, "value", value)).lower()


def _parameters(action: Any) -> Mapping[str, Any]:
    value = _action_value(action, "parameters", {})
    return value if isinstance(value, Mapping) else {}


def _requires_approval(action: Any) -> bool:
    return bool(_action_value(action, "requires_approval", True))


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _is_paid(parameters: Mapping[str, Any]) -> bool:
    for key in ("paid", "is_paid", "chargeable", "requires_charge"):
        if _truthy(parameters.get(key)):
            return True
    for key in ("cost", "price", "amount", "charge_amount", "total_amount"):
        value = _number(parameters.get(key))
        if value is not None and value > 0:
            return True
    return False


def _is_informational(action_type: str, parameters: Mapping[str, Any]) -> bool:
    if action_type in {
        ActionType.SEND_MESSAGE.value,
        "notify",
        "notification",
        "informational_notification",
    }:
        return not _is_paid(parameters) and parameters.get("informational", True) is not False
    return bool(parameters.get("informational") is True and not _is_paid(parameters))


def _is_no_charge_restaurant_move(
    action: Any,
    action_type: str,
    parameters: Mapping[str, Any],
) -> bool:
    change_kind = (
        str(parameters.get("change_kind") or parameters.get("kind") or "").lower().replace("-", "_")
    )
    target_kind = str(_action_value(action, "target_kind", "")).lower().replace("-", "_")
    title = str(_action_value(action, "title", "")).lower()
    restaurant = (
        "restaurant" in change_kind
        or "dining" in change_kind
        or target_kind in {"dining", "restaurant"}
        or "restaurant" in title
        or "dinner" in title
    )
    no_charge = _truthy(parameters.get("no_charge"))
    for key in ("cost", "price", "amount", "charge_amount", "total_amount"):
        value = _number(parameters.get(key))
        if value == 0:
            no_charge = True
    return (
        restaurant
        and no_charge
        and action_type
        in {
            ActionType.UPDATE_TRIP_ITEM.value,
            ActionType.BOOK_RESERVATION.value,
            "restaurant_move",
        }
    )


def _policy_rules(policy: Any | None) -> Mapping[str, Any]:
    if policy is None:
        return {}
    if isinstance(policy, Mapping):
        return policy
    value = getattr(policy, "rules", None)
    if isinstance(value, Mapping):
        return value
    return {}


def _policy_allows_restaurant_move(policy: Any | None) -> bool:
    rules = _policy_rules(policy)
    direct = rules.get("allow_no_charge_restaurant_move")
    if direct is True:
        return True
    for container_key in ("restaurant_move", "restaurant_moves", "auto_allow", "allow"):
        nested = rules.get(container_key)
        if isinstance(nested, Mapping):
            for key in (
                "allow_no_charge",
                "allow_no_charge_restaurant_move",
                "no_charge_restaurant_move",
                "restaurant_move",
            ):
                if nested.get(key) is True:
                    return True
    return False


def _as_uuid(value: Any) -> UUID:
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, AttributeError):
        return uuid5(NAMESPACE_URL, f"vayca:action:{value}")


__all__ = ["PolicyEngine"]
