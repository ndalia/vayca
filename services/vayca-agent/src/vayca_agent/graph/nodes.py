"""Node implementations and conditional routing for the disruption graph."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping

from langgraph.types import interrupt

from vayca_agent.agents.disruption import classify_request
from vayca_agent.domain.enums import PolicyDecisionType
from vayca_agent.recommendation.failures import (
    FailureCategory,
    observation_from_exception,
)

from .dependencies import ResolvedGraphDependencies
from .state import (
    MAX_ERROR_LENGTH,
    MAX_ITEMS,
    GraphState,
    bounded_id,
    bounded_ids,
    bounded_payload,
    bounded_string,
)
from .types import ActionView, ContextSnapshot, DisruptionAnalysis, GraphRequest

Node = Callable[[GraphState], Awaitable[dict[str, object]]]


def make_nodes(dependencies: ResolvedGraphDependencies) -> dict[str, Node]:
    """Build graph nodes bound to one dependency set."""

    async def load_context(state: GraphState) -> dict[str, object]:
        try:
            request = _request_from_state(state)
            context = await dependencies.load_context(request)
            return {
                "request_id": request.request_id,
                "tenant_id": request.tenant_id,
                "user_id": request.user_id or "",
                "conversation_id": request.conversation_id or "",
                "trip_id": request.trip_id or "",
                "event_id": request.event_id or "",
                "message_id": request.message_id or "",
                "external_event_id": request.external_event_id or "",
                "entrypoint": request.entrypoint,
                "request_text": request.text,
                "text": request.text,
                "intent": request.intent or "",
                "event_type": request.event_type or "",
                "payload": dict(request.payload),
                "relevant_item_ids": list(context.relevant_item_ids[:MAX_ITEMS]),
                "affected_item_ids": list(context.affected_item_ids[:MAX_ITEMS]),
                "status": "running",
            }
        except Exception as exc:  # callback failures become resumable graph errors
            return _error("load_context_failed", exc)

    async def classify(state: GraphState) -> dict[str, object]:
        try:
            request = _request_from_state(state)
            intent = classify_request(request)
            return {"intent": bounded_string(intent, limit=100), "status": "running"}
        except Exception as exc:
            return _error("classify_failed", exc)

    async def disruption(state: GraphState) -> dict[str, object]:
        try:
            request = _request_from_state(state)
            context = _context_from_state(state)
            analysis = await dependencies.analyze_disruption(request, context)
            return {
                "affected_item_ids": list(analysis.affected_item_ids[:MAX_ITEMS]),
                "disruption_actionable": analysis.actionable,
                "disruption_summary": bounded_string(analysis.summary),
                "disruption_severity": bounded_string(analysis.severity, limit=50),
                "status": "running",
            }
        except Exception as exc:
            return _error("disruption_analysis_failed", exc)

    async def propose_actions(state: GraphState) -> dict[str, object]:
        try:
            request = _request_from_state(state)
            analysis = _analysis_from_state(state)
            action_ids = [
                _action_id_from_value(action)
                for action in await dependencies.propose_actions(request, analysis)
            ]
            action_ids = [action_id for action_id in action_ids if action_id][:MAX_ITEMS]
            return {
                "proposed_action_ids": action_ids,
                "approval_action_ids": [],
                "approval_ids": [],
                "status": "running",
            }
        except Exception as exc:
            return _error("action_proposal_failed", exc)

    async def policy(state: GraphState) -> dict[str, object]:
        try:
            request = _request_from_state(state)
            action_ids = tuple(state.get("proposed_action_ids", ()))
            outcome = await dependencies.evaluate_policy(request, action_ids)
            decision, reason, required_ids = _policy_fields(outcome)
            if decision not in {item.value for item in PolicyDecisionType}:
                raise ValueError(f"unsupported policy decision: {decision}")
            approval_action_ids = list(required_ids or action_ids)[:MAX_ITEMS]
            if decision != PolicyDecisionType.REQUIRE_APPROVAL.value:
                approval_action_ids = []
            return {
                "policy_decision": decision,
                "policy_reason": bounded_string(outcome.reason),
                "approval_action_ids": approval_action_ids,
                "status": "running",
            }
        except Exception as exc:
            return _error("policy_failed", exc)

    async def ensure_approval(state: GraphState) -> dict[str, object]:
        try:
            request = _request_from_state(state)
            action_ids = tuple(state.get("approval_action_ids", ()))
            if not action_ids:
                raise ValueError("approval route has no action IDs")
            approval_ids: list[str] = []
            for action_id in action_ids:
                key = _approval_idempotency_key(request.request_id, action_id)
                approval_id = await dependencies.ensure_approval(request, action_id, key)
                approval_ids.append(bounded_id(approval_id))
            return {
                "approval_ids": approval_ids,
                "approval_id": approval_ids[0],
                "status": "waiting_approval",
            }
        except Exception as exc:
            return _error("approval_record_failed", exc)

    async def approval(state: GraphState) -> dict[str, object]:
        """Interrupt only after idempotent approval records already exist."""

        try:
            request = _request_from_state(state)
            action_ids = tuple(state.get("approval_action_ids", ()))
            approval_ids = tuple(state.get("approval_ids", ()))
            if not action_ids or not approval_ids:
                raise ValueError("approval context is incomplete")
            actions: list[dict[str, str | None]] = []
            for action_id in action_ids:
                action = await dependencies.get_action(request.tenant_id, action_id)
                if action is None:
                    raise ValueError(f"action {action_id} is unavailable")
                actions.append(_approval_action_payload(action))
        except Exception as exc:
            return _error("approval_context_failed", exc)

        # This is the first non-read-only approval-node operation.  LangGraph
        # re-executes this node on resume; record callbacks therefore happen
        # only after the resume value has been supplied.
        answer = interrupt(
            {
                "type": "approval_request",
                "approval_id": approval_ids[0],
                "approval_ids": list(approval_ids),
                "action_ids": list(action_ids),
                "actions": actions,
                "reason": bounded_string(state.get("policy_reason", "")),
            }
        )
        approved, response = _parse_approval(answer)
        try:
            for approval_id in approval_ids:
                await dependencies.record_approval_response(
                    _request_from_state(state),
                    approval_id,
                    approved,
                    response,
                )
            return {
                "approval_response": "approved" if approved else "rejected",
                "status": "approved" if approved else "rejected",
                "execution_status": "pending" if approved else "skipped",
            }
        except Exception as exc:
            return _error("approval_response_failed", exc)

    async def execute(state: GraphState) -> dict[str, object]:
        try:
            if state.get("execution_status") == "succeeded":
                return {"status": "running"}
            request = _request_from_state(state)
            action_ids = list(state.get("proposed_action_ids", ()))[:MAX_ITEMS]
            executed = set(state.get("executed_action_ids", ()))
            keys = list(state.get("execution_idempotency_keys", ()))
            for action_id in action_ids:
                if action_id in executed:
                    continue
                idempotency_key = _execution_idempotency_key(request.request_id, action_id)
                outcome = await dependencies.execute(request, action_id, idempotency_key)
                if outcome.status == "review":
                    return _error(
                        "execution_requires_review",
                        RuntimeError(outcome.detail),
                        execution_status="review",
                    )
                if outcome.status != "succeeded":
                    raise RuntimeError(outcome.detail or f"execution status: {outcome.status}")
                executed.add(action_id)
                keys.append(idempotency_key)
            return {
                "executed_action_ids": list(executed),
                "execution_idempotency_keys": keys[:MAX_ITEMS],
                "execution_status": "succeeded" if action_ids else "skipped",
                "status": "running",
            }
        except Exception as exc:
            return _error("execution_failed", exc, execution_status="failed")

    async def verify(state: GraphState) -> dict[str, object]:
        try:
            if state.get("execution_status") == "skipped":
                return {"verification_status": "not_required", "status": "running"}
            request = _request_from_state(state)
            action_ids = tuple(state.get("executed_action_ids", ()))
            result = await dependencies.verify(request, action_ids)
            if not result.verified:
                raise RuntimeError(result.detail or "verification did not pass")
            return {"verification_status": "verified", "status": "running"}
        except Exception as exc:
            return _error("verification_failed", exc)

    async def persist(state: GraphState) -> dict[str, object]:
        try:
            await dependencies.persist(dict(state))
            return {"persisted": True, "status": state.get("status", "running")}
        except Exception as exc:
            return _error("persistence_failed", exc)

    async def error(state: GraphState) -> dict[str, object]:
        code = bounded_string(state.get("error_code", "graph_failed"), limit=100)
        try:
            await dependencies.record_failure(state)
        except Exception:
            pass
        return {
            "status": "failed",
            "response_text": f"I couldn't complete this request ({code}).",
        }

    async def respond(state: GraphState) -> dict[str, object]:
        try:
            response = await dependencies.respond(dict(state))
        except Exception:
            response = str(state.get("response_text", "The request could not be completed."))
        status = state.get("status", "completed")
        if status == "running":
            status = "completed"
        return {"response_text": bounded_string(response), "status": status}

    return {
        "load_context": load_context,
        "classify": classify,
        "disruption": disruption,
        "propose_actions": propose_actions,
        "policy": policy,
        "ensure_approval": ensure_approval,
        "approval": approval,
        "execute": execute,
        "verify": verify,
        "persist": persist,
        "error": error,
        "respond": respond,
    }


def route_error_or(next_node: str) -> Callable[[GraphState], str]:
    def route(state: GraphState) -> str:
        return "error" if state.get("error_code") else next_node

    return route


def route_policy(state: GraphState) -> str:
    if state.get("error_code"):
        return "error"
    decision = state.get("policy_decision")
    if decision == PolicyDecisionType.REQUIRE_APPROVAL.value:
        return "ensure_approval"
    if decision == PolicyDecisionType.ALLOW.value:
        return "execute"
    return "persist"


def route_approval(state: GraphState) -> str:
    if state.get("error_code"):
        return "error"
    if state.get("approval_response") == "approved":
        return "execute"
    return "persist"


def _request_from_state(state: Mapping[str, object]) -> GraphRequest:
    request_id = bounded_id(state.get("request_id"))
    tenant_id = bounded_id(state.get("tenant_id"))
    if not request_id or not tenant_id:
        raise ValueError("request_id and tenant_id are required")
    text = bounded_string(state.get("request_text") or state.get("text"))
    raw_entrypoint = bounded_string(state.get("entrypoint"), limit=20)
    entrypoint = raw_entrypoint or (
        "event" if state.get("event_type") or state.get("event_id") else "message"
    )
    if entrypoint not in {"event", "message"}:
        raise ValueError(f"unsupported entrypoint: {entrypoint}")
    return GraphRequest(
        request_id=request_id,
        tenant_id=tenant_id,
        user_id=_optional_id(state.get("user_id")),
        conversation_id=_optional_id(state.get("conversation_id")),
        trip_id=_optional_id(state.get("trip_id")),
        event_id=_optional_id(state.get("event_id")),
        message_id=_optional_id(state.get("message_id")),
        external_event_id=_optional_id(state.get("external_event_id")),
        entrypoint=entrypoint,
        intent=_optional_string(state.get("intent"), 100),
        text=text,
        event_type=_optional_string(state.get("event_type"), 200),
        payload=bounded_payload(state.get("payload")),
    )


def _context_from_state(state: Mapping[str, object]) -> ContextSnapshot:
    return ContextSnapshot(
        relevant_item_ids=tuple(bounded_ids(state.get("relevant_item_ids"))),
        affected_item_ids=tuple(bounded_ids(state.get("affected_item_ids"))),
    )


def _analysis_from_state(state: Mapping[str, object]) -> DisruptionAnalysis:
    return DisruptionAnalysis(
        actionable=bool(state.get("disruption_actionable")),
        summary=bounded_string(state.get("disruption_summary")),
        affected_item_ids=tuple(bounded_ids(state.get("affected_item_ids"))),
        severity=bounded_string(state.get("disruption_severity"), limit=50) or "none",
    )


def _approval_action_payload(action: object) -> dict[str, str | None]:
    view = _as_action_view(action)
    return {
        "action_id": bounded_id(view.action_id),
        "action_type": bounded_string(view.action_type, limit=100),
        "title": bounded_string(view.title, limit=300),
        "description": bounded_string(view.description),
        "target_item_id": bounded_id(view.target_item_id) if view.target_item_id else None,
    }


def _as_action_view(action: object) -> ActionView:
    if isinstance(action, ActionView):
        return action
    action_id = _action_id_from_value(action)
    action_type = getattr(action, "action_type", "update_trip_item")
    return ActionView(
        action_id=action_id,
        action_type=bounded_string(action_type, limit=100),
        title=bounded_string(getattr(action, "title", "Proposed itinerary action"), limit=300),
        description=bounded_string(getattr(action, "description", "")),
        target_item_id=_optional_id(getattr(action, "target_item_id", None)),
        requires_approval=bool(getattr(action, "requires_approval", True)),
        idempotency_key=bounded_string(getattr(action, "idempotency_key", "")),
    )


def _action_id_from_value(action: object) -> str:
    if isinstance(action, str):
        return bounded_id(action)
    value = getattr(action, "action_id", None) or getattr(action, "id", None)
    return bounded_id(value)


def _policy_fields(outcome: object) -> tuple[str, str, tuple[str, ...]]:
    decision_value = getattr(outcome, "decision", "")
    reason_value = getattr(outcome, "reason", None)
    if reason_value is None:
        reason_value = getattr(decision_value, "reason", None)
    if reason_value is None:
        reason_value = getattr(outcome, "explanation", "")
    nested_decision = getattr(decision_value, "decision", decision_value)
    decision = bounded_string(getattr(nested_decision, "value", nested_decision), limit=50)
    approval_ids = getattr(outcome, "approval_action_ids", ())
    if not approval_ids:
        proposed_action_id = getattr(decision_value, "proposed_action_id", None)
        if proposed_action_id is not None:
            approval_ids = (str(proposed_action_id),)
    return (
        decision,
        bounded_string(reason_value),
        tuple(bounded_id(action_id) for action_id in approval_ids),
    )


def _parse_approval(answer: object) -> tuple[bool, str]:
    if isinstance(answer, bool):
        return answer, "approved" if answer else "rejected"
    if isinstance(answer, Mapping):
        approved = answer.get("approved")
        if isinstance(approved, bool):
            return approved, bounded_string(answer.get("response") or answer.get("reason"))
        answer = answer.get("decision") or answer.get("status")
    if isinstance(answer, str):
        normalized = answer.strip().lower()
        if normalized in {"approve", "approved", "yes", "true"}:
            return True, answer[:MAX_ERROR_LENGTH]
        if normalized in {"reject", "rejected", "no", "false"}:
            return False, answer[:MAX_ERROR_LENGTH]
    raise ValueError("approval resume must be a boolean or an approved/rejected decision")


def _approval_idempotency_key(request_id: str, action_id: str) -> str:
    return f"approval:{request_id}:{action_id}"


def _execution_idempotency_key(request_id: str, action_id: str) -> str:
    return f"execution:{request_id}:{action_id}"


def _optional_id(value: object) -> str | None:
    return bounded_id(value) if value is not None and str(value) else None


def _optional_string(value: object, limit: int) -> str | None:
    result = bounded_string(value, limit=limit) if value is not None else ""
    return result or None


def _error(code: str, exc: Exception, **extra: object) -> dict[str, object]:
    observation = observation_from_exception(
        exc,
        provider="agent",
        operation=code,
        stage="agent",
        safe_context={"boundary": code},
    )
    if observation.category is FailureCategory.PROVIDER_CONTRACT:
        observation = observation.model_copy(
            update={
                "category": FailureCategory.INTERNAL,
                "code": "agent_boundary_error",
            }
        )
    return {
        "error_code": bounded_string(code, limit=100),
        "error_message": bounded_string(str(exc), limit=MAX_ERROR_LENGTH),
        "failure_observation": observation.packet(),
        "status": "failed",
        **extra,
    }
