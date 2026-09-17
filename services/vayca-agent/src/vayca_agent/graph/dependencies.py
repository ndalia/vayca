"""Async callback seams and credential-free defaults for the graph."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from uuid import NAMESPACE_URL, uuid5

from vayca_agent.agents.disruption import find_disruption
from vayca_agent.domain.enums import PolicyDecisionType

from .state import bounded_ids
from .types import (
    ActionView,
    ContextSnapshot,
    DisruptionAnalysis,
    ExecutionOutcome,
    GraphRequest,
    PolicyOutcome,
    VerificationOutcome,
)

LoadContext = Callable[[GraphRequest], Awaitable[ContextSnapshot]]
AnalyzeDisruption = Callable[[GraphRequest, ContextSnapshot], Awaitable[DisruptionAnalysis]]
ProposeActions = Callable[[GraphRequest, DisruptionAnalysis], Awaitable[Sequence[str]]]
GetAction = Callable[[str, str], Awaitable[ActionView | None]]
EvaluatePolicy = Callable[[GraphRequest, Sequence[str]], Awaitable[PolicyOutcome]]
EnsureApproval = Callable[[GraphRequest, str, str], Awaitable[str]]
RecordApprovalResponse = Callable[[GraphRequest, str, bool, str], Awaitable[None]]
RecordFailure = Callable[[Mapping[str, object]], Awaitable[None]]
ExecuteAction = Callable[[GraphRequest, str, str], Awaitable[ExecutionOutcome]]
VerifyExecution = Callable[[GraphRequest, Sequence[str]], Awaitable[VerificationOutcome]]
PersistState = Callable[[Mapping[str, object]], Awaitable[None]]
Respond = Callable[[Mapping[str, object]], Awaitable[str]]


class _DeterministicBackend:
    """An in-memory fake backend used only when a service does not inject seams."""

    def __init__(self) -> None:
        self.actions: dict[tuple[str, str], ActionView] = {}
        self.approvals: dict[str, str] = {}
        self.executions: dict[str, ExecutionOutcome] = {}
        self.snapshots: list[dict[str, object]] = []

    async def load_context(self, request: GraphRequest) -> ContextSnapshot:
        payload = request.payload
        affected = _payload_ids(payload, "affected_item_ids")
        relevant = _payload_ids(payload, "relevant_item_ids")
        return ContextSnapshot(
            relevant_item_ids=tuple(relevant),
            affected_item_ids=tuple(affected or relevant),
            context_found=True,
        )

    async def analyze_disruption(
        self,
        request: GraphRequest,
        context: ContextSnapshot,
    ) -> DisruptionAnalysis:
        return find_disruption(request, context)

    async def propose_actions(
        self,
        request: GraphRequest,
        analysis: DisruptionAnalysis,
    ) -> Sequence[str]:
        if not analysis.actionable:
            return ()
        targets: Sequence[str | None] = analysis.affected_item_ids or (None,)
        result: list[str] = []
        for target_item_id in targets[:100]:
            target = target_item_id or "trip"
            action_id = str(
                uuid5(
                    NAMESPACE_URL,
                    f"vayca:action:{request.request_id}:{target}",
                )
            )
            idempotency_key = f"action:{request.request_id}:{action_id}"
            self.actions[(request.tenant_id, action_id)] = ActionView(
                action_id=action_id,
                action_type="update_trip_item",
                target_item_id=target_item_id,
                title="Review the disrupted itinerary",
                description=analysis.summary,
                requires_approval=True,
                idempotency_key=idempotency_key,
            )
            result.append(action_id)
        return result

    async def get_action(self, tenant_id: str, action_id: str) -> ActionView | None:
        return self.actions.get((tenant_id, action_id))

    async def evaluate_policy(
        self,
        request: GraphRequest,
        action_ids: Sequence[str],
    ) -> PolicyOutcome:
        if not action_ids:
            return PolicyOutcome(
                decision=PolicyDecisionType.ALLOW.value,
                reason="No action is required.",
            )
        unknown = [
            action_id
            for action_id in action_ids
            if (request.tenant_id, action_id) not in self.actions
        ]
        if unknown:
            return PolicyOutcome(
                decision=PolicyDecisionType.DENY.value,
                reason="An action could not be loaded in the tenant scope.",
            )
        requiring = tuple(
            action_id
            for action_id in action_ids
            if self.actions[(request.tenant_id, action_id)].requires_approval
        )
        if requiring:
            return PolicyOutcome(
                decision=PolicyDecisionType.REQUIRE_APPROVAL.value,
                reason="An itinerary-changing action requires human approval.",
                approval_action_ids=requiring,
            )
        return PolicyOutcome(
            decision=PolicyDecisionType.ALLOW.value,
            reason="The proposed action is within policy.",
        )

    async def ensure_approval(
        self,
        request: GraphRequest,
        action_id: str,
        idempotency_key: str,
    ) -> str:
        existing = self.approvals.get(idempotency_key)
        if existing is not None:
            return existing
        approval_id = str(uuid5(NAMESPACE_URL, f"vayca:approval:{idempotency_key}"))
        self.approvals[idempotency_key] = approval_id
        return approval_id

    async def record_approval_response(
        self,
        request: GraphRequest,
        approval_id: str,
        approved: bool,
        response: str,
    ) -> None:
        # The fake keeps the callback side-effect-free apart from its bounded map.
        self.approvals[f"response:{approval_id}"] = "approved" if approved else "rejected"

    async def record_failure(self, state: Mapping[str, object]) -> None:
        return None

    async def execute(
        self,
        request: GraphRequest,
        action_id: str,
        idempotency_key: str,
    ) -> ExecutionOutcome:
        existing = self.executions.get(idempotency_key)
        if existing is not None:
            return existing
        outcome = ExecutionOutcome(
            status="succeeded",
            execution_id=str(uuid5(NAMESPACE_URL, f"vayca:execution:{idempotency_key}")),
            detail="Simulated idempotent execution completed.",
        )
        self.executions[idempotency_key] = outcome
        return outcome

    async def verify(
        self,
        request: GraphRequest,
        action_ids: Sequence[str],
    ) -> VerificationOutcome:
        return VerificationOutcome(verified=True, detail="Simulated verification passed.")

    async def persist(self, state: Mapping[str, object]) -> None:
        self.snapshots.append(dict(state))

    async def respond(self, state: Mapping[str, object]) -> str:
        if state.get("error_code"):
            return f"I couldn't complete this request ({state['error_code']})."
        if state.get("approval_response") == "rejected":
            return "No changes were made; approval was rejected."
        if state.get("policy_decision") == PolicyDecisionType.DENY.value:
            return f"I couldn't apply the request: {state.get('policy_reason', 'policy denied')}"
        action_ids = state.get("proposed_action_ids", [])
        action_count = len(action_ids) if isinstance(action_ids, (list, tuple)) else 0
        if action_count == 0:
            return "No itinerary disruption requiring action was found."
        if state.get("execution_status") == "succeeded":
            return f"Done — applied {action_count} itinerary action(s)."
        return "The request was recorded without making itinerary changes."


@dataclass(slots=True)
class GraphDependencies:
    """Async seams the API/worker can replace with canonical persistence services.

    Constructing this dataclass with no arguments creates deterministic local
    callbacks.  Every callback receives IDs or bounded DTOs; no domain record is
    stored in LangGraph state.
    """

    load_context: LoadContext | None = None
    analyze_disruption: AnalyzeDisruption | None = None
    propose_actions: ProposeActions | None = None
    get_action: GetAction | None = None
    evaluate_policy: EvaluatePolicy | None = None
    ensure_approval: EnsureApproval | None = None
    record_approval_response: RecordApprovalResponse | None = None
    record_failure: RecordFailure | None = None
    execute: ExecuteAction | None = None
    verify: VerifyExecution | None = None
    persist: PersistState | None = None
    respond: Respond | None = None
    _default_backend: _DeterministicBackend = field(init=False, repr=False)

    def __post_init__(self) -> None:
        backend = _DeterministicBackend()
        self._default_backend = backend
        self.load_context = self.load_context or backend.load_context
        self.analyze_disruption = self.analyze_disruption or backend.analyze_disruption
        self.propose_actions = self.propose_actions or backend.propose_actions
        self.get_action = self.get_action or backend.get_action
        self.evaluate_policy = self.evaluate_policy or backend.evaluate_policy
        self.ensure_approval = self.ensure_approval or backend.ensure_approval
        self.record_approval_response = (
            self.record_approval_response or backend.record_approval_response
        )
        self.record_failure = self.record_failure or backend.record_failure
        self.execute = self.execute or backend.execute
        self.verify = self.verify or backend.verify
        self.persist = self.persist or backend.persist
        self.respond = self.respond or backend.respond

    def resolved(self) -> ResolvedGraphDependencies:
        """Return non-optional callbacks for graph construction and type checking."""

        assert self.load_context is not None
        assert self.analyze_disruption is not None
        assert self.propose_actions is not None
        assert self.get_action is not None
        assert self.evaluate_policy is not None
        assert self.ensure_approval is not None
        assert self.record_approval_response is not None
        assert self.record_failure is not None
        assert self.execute is not None
        assert self.verify is not None
        assert self.persist is not None
        assert self.respond is not None
        return ResolvedGraphDependencies(
            load_context=self.load_context,
            analyze_disruption=self.analyze_disruption,
            propose_actions=self.propose_actions,
            get_action=self.get_action,
            evaluate_policy=self.evaluate_policy,
            ensure_approval=self.ensure_approval,
            record_approval_response=self.record_approval_response,
            record_failure=self.record_failure,
            execute=self.execute,
            verify=self.verify,
            persist=self.persist,
            respond=self.respond,
        )


@dataclass(frozen=True, slots=True)
class ResolvedGraphDependencies:
    load_context: LoadContext
    analyze_disruption: AnalyzeDisruption
    propose_actions: ProposeActions
    get_action: GetAction
    evaluate_policy: EvaluatePolicy
    ensure_approval: EnsureApproval
    record_approval_response: RecordApprovalResponse
    record_failure: RecordFailure
    execute: ExecuteAction
    verify: VerifyExecution
    persist: PersistState
    respond: Respond


def _payload_ids(payload: Mapping[str, object], key: str) -> list[str]:
    value = payload.get(key)
    return bounded_ids(value)
