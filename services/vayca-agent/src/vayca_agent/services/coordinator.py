"""Persistence-backed callbacks for the explicit LangGraph workflow."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import JSONB

from vayca_agent.channels.registry import ChannelRegistry, build_channel_registry
from vayca_agent.db.models import (
    AgentRun,
    Approval,
    AuditLog,
    Conversation,
    ExecutionRecord,
    InboundWork,
    Message,
    OutboundDelivery,
    ProposedAction,
    TripItemTraveler,
    TripTraveler,
    UserFeedback,
)
from vayca_agent.db.repositories import (
    ApprovalAlreadyResolvedError,
    NotFoundError,
    Repository,
    TenantScopeError,
)
from vayca_agent.db.session import UnitOfWork, check_inbox_claim
from vayca_agent.domain.actions import ProposedAction as ProposedActionContract
from vayca_agent.domain.enums import (
    ActionType,
    ApprovalStatus,
    Channel,
    EventProcessingStatus,
    ExecutionStatus,
    PolicyDecisionType,
    TripItemKind,
    TripStatus,
)
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment, OutboundMessage
from vayca_agent.domain.providers import FlightObservation
from vayca_agent.graph.dependencies import GraphDependencies
from vayca_agent.graph.types import (
    ActionView,
    ContextSnapshot,
    DisruptionAnalysis,
    ExecutionOutcome,
    GraphRequest,
    PolicyOutcome,
    VerificationOutcome,
)
from vayca_agent.providers.registry import ProviderRegistry, build_provider_registry

from .conversation_state import is_flight_assignment_reply
from .experience import ExperienceStore
from .flight import FlightService
from .impact_analysis import ImpactAnalysis, ImpactAnalysisService
from .messaging import MessagingFormatter
from .modeling import ModelRequest
from .outbox import queue_reply
from .plans import itinerary_revision
from .policy_engine import PolicyEngine
from .recommendation_store import RecommendationStore
from .reservation_extractor import (
    ReservationExtraction,
    local_airport_date,
    local_airport_datetime_for_clock,
)
from .trip_intake import (
    airport_city,
    connected,
    home_airport,
    trip_list,
    trip_number,
    trip_query_clues,
)
from .user_memory import memory_reply, save_memory

SessionFactory = Callable[[], Any]
_TELEMETRY_FIELDS = {
    "memory_key",
    "status",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "http_status",
    "intent",
    "source_message_id",
    "trip_id",
    "evidence_count",
    "source_ids",
    "run_id",
    "route",
    "reason_codes",
    "pending_question",
    "selected_trip_id",
    "superseded",
    "handler",
    "active_flow_id",
    "flow_type",
}
_ONBOARDING_INTERESTS = {
    "vayca:onboarding:interest:food": "food and local restaurants",
    "vayca:onboarding:interest:culture": "culture and history",
    "vayca:onboarding:interest:outdoors": "nature and the outdoors",
}
_ONBOARDING_INTEREST_CHOICES = [
    {"id": key, "title": title}
    for key, title in (
        ("vayca:onboarding:interest:food", "Food & drink"),
        ("vayca:onboarding:interest:culture", "Culture & history"),
        ("vayca:onboarding:interest:outdoors", "Nature & outdoors"),
    )
]
_ONBOARDING_PACE_BY_ID = {
    "vayca:onboarding:pace:relaxed": "relaxed",
    "vayca:onboarding:pace:balanced": "balanced",
    "vayca:onboarding:pace:packed": "packed",
}
_ONBOARDING_PACE_BY_TEXT = {
    "relaxed": "relaxed",
    "relaxed pace": "relaxed",
    "take it slow": "relaxed",
    "balanced": "balanced",
    "balanced pace": "balanced",
    "a mix": "balanced",
    "a balanced mix": "balanced",
    "packed": "packed",
    "packed pace": "packed",
    "see a lot": "packed",
}
_ONBOARDING_PACE_CHOICES = [
    {"id": "vayca:onboarding:pace:relaxed", "title": "Take it slow"},
    {"id": "vayca:onboarding:pace:balanced", "title": "A balanced mix"},
    {"id": "vayca:onboarding:pace:packed", "title": "See a lot"},
]


def _onboarding_question(step: str) -> str:
    if step == "pace":
        return "What pace do you usually like? Reply relaxed, balanced, or packed, or tap a choice."
    return (
        "What do you enjoy when you travel? Tell me a few interests, such as food, "
        "museums, nature, or nightlife, or tap a starting point."
    )


def _onboarding_action_choices() -> list[dict[str, str]]:
    from .conversation_intent import INTENT_CHOICES, ONBOARDING_ACTION_CHOICES

    return [
        {"id": key, "title": title}
        for key, title in {**INTENT_CHOICES, **ONBOARDING_ACTION_CHOICES}.items()
    ]


def _legacy_onboarding_complete(metadata: Mapping[str, Any]) -> bool:
    return metadata.get("home_base_confirmed") is True and metadata.get("reminders_opt_in") in (
        True,
        False,
    )


@dataclass(slots=True)
class ApplicationCoordinator:
    """Bind domain services and external registries to tenant-scoped storage."""

    session_factory: SessionFactory
    provider_registry: ProviderRegistry | None = None
    channel_registry: ChannelRegistry | None = None
    unit_of_work_factory: Callable[[], UnitOfWork] | None = None
    impact_service: ImpactAnalysisService = field(default_factory=ImpactAnalysisService)
    policy_engine: PolicyEngine = field(default_factory=PolicyEngine)
    formatter: MessagingFormatter = field(default_factory=MessagingFormatter)
    weather_service: Any | None = None
    flight_service: FlightService | None = None
    onboarding_flow_id: str | None = None
    preference_flow_id: str | None = None
    recommendation_flow_id: str | None = None
    learning_model: Any | None = None
    planning_model: Any | None = None
    itinerary_base_url: str | None = None
    google_maps_embed_api_key: str | None = field(default=None, repr=False)
    recommendation_client: Any | None = None
    recommendation_model: str = "gpt-4.1-mini"
    recommendation_backend: str = "web"
    recommendation_cache_ttl_seconds: float = 300
    recommendation_cache_max_entries: int = 256
    recommendation_policy: str = "PROVEN_ONLY"
    recommendation_provider_call_budget: int = 12
    recommendation_provider: Any | None = None
    model_router: Any | None = None
    place_provider: Any | None = None
    routing_provider: Any | None = None
    recommendation_store: RecommendationStore | None = None
    experience_store: ExperienceStore | None = None
    _approval_threads: dict[tuple[UUID, UUID], str] = field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self.provider_registry = self.provider_registry or build_provider_registry()
        self.channel_registry = self.channel_registry or build_channel_registry()
        if self.weather_service is None:
            from .weather import WeatherService

            self.weather_service = WeatherService(self.provider_registry.weather)
        if self.flight_service is None:
            self.flight_service = FlightService(self.provider_registry.flight)
        if self.experience_store is None:
            self.experience_store = ExperienceStore(self._unit_of_work)
        if self.recommendation_store is None:
            self.recommendation_store = RecommendationStore(self._unit_of_work)
        if self.place_provider is None:
            search_provider = self.provider_registry.get("search")
            if search_provider is not None:
                from vayca_agent.recommendation import (
                    CachedPlaceProvider,
                    SearchProviderPlaceAdapter,
                )

                self.place_provider = CachedPlaceProvider(
                    SearchProviderPlaceAdapter(search_provider),
                    ttl_seconds=self.recommendation_cache_ttl_seconds,
                    max_entries=self.recommendation_cache_max_entries,
                )
        if self.routing_provider is None:
            maps_provider = self.provider_registry.get("maps")
            if maps_provider is not None:
                from vayca_agent.recommendation import MapsRoutingAdapter

                self.routing_provider = MapsRoutingAdapter(maps_provider)

    async def aclose(self) -> None:
        """Close provider clients owned by the coordinator."""

        if self.recommendation_provider is not None:
            await self.recommendation_provider.aclose()
        elif self.recommendation_client is not None:
            await self.recommendation_client.close()
        place_close = getattr(self.place_provider, "aclose", None)
        if place_close is not None and self.place_provider is not self.recommendation_provider:
            result = place_close()
            if hasattr(result, "__await__"):
                await result
        route_close = getattr(self.routing_provider, "aclose", None)
        if route_close is not None and self.routing_provider is not self.place_provider:
            result = route_close()
            if hasattr(result, "__await__"):
                await result
        registry = self.provider_registry
        providers = getattr(registry, "_providers", {}) if registry is not None else {}
        closed: set[int] = set()
        for provider in providers.values():
            if id(provider) in closed:
                continue
            close = getattr(provider, "aclose", None)
            if close is not None:
                result = close()
                if hasattr(result, "__await__"):
                    await result
                closed.add(id(provider))

    def graph_dependencies(self) -> GraphDependencies:
        """Return callback seams with canonical persistence behind each write."""

        return GraphDependencies(
            load_context=self.load_context,
            analyze_disruption=self.analyze_disruption,
            propose_actions=self.propose_actions,
            get_action=self.get_action,
            evaluate_policy=self.evaluate_policy,
            ensure_approval=self.ensure_approval,
            record_approval_response=self.record_approval_response,
            record_failure=self.record_graph_failure,
            execute=self.execute,
            verify=self.verify,
            persist=self.persist,
            respond=self.respond,
        )

    as_graph_dependencies = graph_dependencies
    dependencies = graph_dependencies

    async def load_context(self, request: GraphRequest) -> ContextSnapshot:
        trip_id = _request_trip_id(request, required=False)
        payload_ids = _payload_ids(request.payload, "relevant_item_ids")
        if trip_id is None:
            changed = _payload_id(request.payload, "changed_item_id", "item_id", "trip_item_id")
            affected = _payload_ids(request.payload, "affected_item_ids")
            return ContextSnapshot(
                relevant_item_ids=tuple(payload_ids),
                affected_item_ids=tuple(affected or ([changed] if changed else [])),
                context_found=bool(payload_ids or changed or affected),
            )

        tenant_id = _uuid(request.tenant_id, "tenant_id")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            trip = await repo.get_trip(tenant_id, trip_id)
            if trip is None:
                raise NotFoundError(f"trip {trip_id} is not in tenant scope")
            await self._assert_user_access(repo, request, trip)
            items = await repo.list_trip_items(tenant_id, trip_id)
            changed_id = _resolve_changed_item(request.payload, items)
            return ContextSnapshot(
                relevant_item_ids=tuple(str(item.id) for item in items),
                affected_item_ids=(str(changed_id),) if changed_id else (),
                context_found=True,
            )

    async def analyze_disruption(
        self,
        request: GraphRequest,
        context: ContextSnapshot,
    ) -> DisruptionAnalysis:
        trip_id = _request_trip_id(request, required=False)
        if trip_id is None:
            from vayca_agent.agents.disruption import find_disruption

            return find_disruption(request, context)
        impact = await self._impact(request)
        if not _is_delay_signal(request.payload, impact):
            return DisruptionAnalysis(
                actionable=False,
                summary="No disruption signal was found.",
                affected_item_ids=(),
                severity="none",
            )
        changed_label = str(
            request.payload.get("flight_number")
            or request.payload.get("changed_item_id")
            or impact.changed_item_id
        )
        details = [f"{item.title}: {item.status.label}" for item in impact.impacts if item.affected]
        summary = f"Changed: {changed_label} arrival timing." + (
            f" Affected: {', '.join(details)}." if details else " No dependent item is unreachable."
        )
        return DisruptionAnalysis(
            actionable=impact.actionable,
            summary=summary,
            affected_item_ids=tuple(str(item_id) for item_id in impact.affected_item_ids),
            severity=impact.severity,
        )

    async def propose_actions(
        self,
        request: GraphRequest,
        analysis: DisruptionAnalysis,
    ) -> Sequence[str]:
        if not analysis.actionable or _request_trip_id(request, required=False) is None:
            return ()
        impact = await self._impact(request)
        tenant_id = _uuid(request.tenant_id, "tenant_id")
        trip_id = _request_trip_id(request, required=True)
        assert trip_id is not None
        result: list[str] = []
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            await self._assert_trip_access(repo, request, trip_id)
            for item_impact in impact.impacts:
                if not item_impact.affected:
                    continue
                target_id = _uuid(item_impact.item_id, "target_item_id")
                kind = item_impact.kind
                is_dining = kind in {"dining", "restaurant"}
                action_type = (
                    ActionType.UPDATE_TRIP_ITEM if is_dining else ActionType.CONTACT_PROVIDER
                )
                key = f"action:{request.request_id}:{target_id}:{item_impact.status.value}"
                action = await repo.get_proposed_action_by_idempotency(tenant_id, key)
                if action is None:
                    parameters: dict[str, Any] = {
                        "impact_status": item_impact.status.value,
                        "slack_minutes": item_impact.slack_minutes,
                        "simulated": True,
                    }
                    if is_dining:
                        parameters.update({"change_kind": "restaurant_move", "no_charge": True})
                    action = await repo.create_proposed_action(
                        tenant_id,
                        trip_id=trip_id,
                        action_type=action_type,
                        target_item_id=target_id,
                        title=(
                            f"Move {item_impact.title}"
                            if is_dining
                            else f"Confirm {item_impact.title}"
                        ),
                        description=item_impact.reason,
                        rationale=analysis.summary,
                        parameters=parameters,
                        requires_approval=True,
                        idempotency_key=key,
                        action_id=uuid5(NAMESPACE_URL, f"vayca:{tenant_id}:{key}"),
                    )
                    await repo.create_audit_log(
                        tenant_id,
                        event_type="action_proposed",
                        entity_type="proposed_action",
                        entity_id=action.id,
                        actor_user_id=_request_user_id(request),
                        details={"impact_status": item_impact.status.value},
                    )
                result.append(str(action.id))
        return result

    async def get_action(self, tenant_id: str, action_id: str) -> ActionView | None:
        tenant = _uuid(tenant_id, "tenant_id")
        action_uuid = _uuid(action_id, "action_id")
        async with self._unit_of_work() as uow:
            row = await _repo(uow).get_proposed_action(tenant, action_uuid)
            return _action_view(row) if row is not None else None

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
        tenant_id = _uuid(request.tenant_id, "tenant_id")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            policies = await repo.list_travel_policies(
                tenant_id,
                user_id=_request_user_id(request),
                enabled_only=True,
            )
            policy = next(
                (item for item in policies if item.user_id == _request_user_id(request)), None
            )
            policy = policy or next((item for item in policies if item.user_id is None), None)
            results = []
            for action_id in action_ids:
                action = await repo.get_proposed_action(tenant_id, _uuid(action_id, "action_id"))
                if action is None:
                    return PolicyOutcome(
                        decision=PolicyDecisionType.DENY.value,
                        reason="An action could not be loaded in the tenant scope.",
                    )
                result = self.policy_engine.evaluate(
                    _action_contract(action),
                    policy=policy,
                )
                results.append(result)

        denied = [item for item in results if item.decision.decision is PolicyDecisionType.DENY]
        if denied:
            return PolicyOutcome(
                decision=PolicyDecisionType.DENY.value,
                reason=denied[0].decision.reason,
            )
        requiring = tuple(
            str(action_id)
            for action_id, result in zip(action_ids, results, strict=False)
            if result.decision.decision is PolicyDecisionType.REQUIRE_APPROVAL
        )
        if requiring:
            return PolicyOutcome(
                decision=PolicyDecisionType.REQUIRE_APPROVAL.value,
                reason=" ".join(
                    item.decision.reason for item in results if item.decision.requires_approval
                ),
                approval_action_ids=requiring,
            )
        return PolicyOutcome(
            decision=PolicyDecisionType.ALLOW.value,
            reason="All proposed actions are within the active policy.",
        )

    async def ensure_approval(
        self,
        request: GraphRequest,
        action_id: str,
        idempotency_key: str,
    ) -> str:
        tenant_id = _uuid(request.tenant_id, "tenant_id")
        action_uuid = _uuid(action_id, "action_id")
        approval_uuid = uuid5(NAMESPACE_URL, f"vayca:{tenant_id}:{idempotency_key}")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            action = await repo.get_proposed_action(tenant_id, action_uuid)
            if action is None:
                raise NotFoundError(f"action {action_uuid} is not in tenant scope")
            graph_thread_id = _request_thread_id(request)
            existing = await repo.get_approval(tenant_id, approval_uuid)
            approval = await repo.ensure_approval(
                tenant_id,
                trip_id=action.trip_id,
                proposed_action_id=action.id,
                requested_by_user_id=_request_user_id(request),
                graph_thread_id=graph_thread_id,
                approval_id=approval_uuid,
            )
            self._approval_threads[(tenant_id, approval.id)] = graph_thread_id
            if existing is None:
                await repo.create_audit_log(
                    tenant_id,
                    event_type="approval_requested",
                    entity_type="approval",
                    entity_id=approval.id,
                    actor_user_id=_request_user_id(request),
                    details={
                        "proposed_action_id": str(action.id),
                        "graph_thread_id": graph_thread_id,
                    },
                )
            return str(approval.id)

    async def record_approval_response(
        self,
        request: GraphRequest,
        approval_id: str,
        approved: bool,
        response: str,
    ) -> None:
        tenant_id = _uuid(request.tenant_id, "tenant_id")
        approval_uuid = _uuid(approval_id, "approval_id")
        status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            existing = await repo.get_approval(tenant_id, approval_uuid)
            if existing is None:
                raise NotFoundError(f"approval {approval_uuid} is not in tenant scope")
            await self._assert_trip_access(repo, request, existing.trip_id)
            if existing.requested_by_user_id != _request_user_id(request):
                raise TenantScopeError("approval response is outside requesting owner scope")
            if existing.status is not ApprovalStatus.PENDING:
                if existing.status is status:
                    return
                raise ApprovalAlreadyResolvedError(
                    f"approval {approval_uuid} is already {existing.status.value}"
                )
            resolved = await repo.resolve_approval(
                tenant_id,
                approval_uuid,
                status=status,
                response=response,
                responded_by_user_id=_request_user_id(request),
            )
            await repo.create_audit_log(
                tenant_id,
                event_type="approval_responded",
                entity_type="approval",
                entity_id=resolved.id,
                actor_user_id=_request_user_id(request),
                details={"status": status.value},
            )

    async def execute(
        self,
        request: GraphRequest,
        action_id: str,
        idempotency_key: str,
    ) -> ExecutionOutcome:
        tenant_id = _uuid(request.tenant_id, "tenant_id")
        action_uuid = _uuid(action_id, "action_id")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            action = await repo.get_proposed_action(tenant_id, action_uuid)
            if action is None:
                raise NotFoundError(f"action {action_uuid} is not in tenant scope")
            execution, inserted = await repo.get_or_create_execution(
                tenant_id,
                proposed_action_id=action.id,
                idempotency_key=idempotency_key,
            )
            await self._assert_trip_access(repo, request, action.trip_id)
            if not inserted and execution.status is ExecutionStatus.SUCCEEDED:
                return ExecutionOutcome(
                    status="succeeded",
                    execution_id=str(execution.id),
                    detail="Idempotent execution already succeeded.",
                )
            if not inserted:
                return ExecutionOutcome(
                    status="review",
                    execution_id=str(execution.id),
                    detail="Execution outcome requires review before any retry.",
                )
            await repo.update_execution(
                tenant_id,
                execution.id,
                status=ExecutionStatus.RUNNING,
                started_at=datetime.now(UTC),
            )
            action_contract = _action_contract(action)

        try:
            assert self.provider_registry is not None
            provider_result = await self.provider_registry.executor.execute(
                action_contract,
                idempotency_key=idempotency_key,
            )
            succeeded = bool(provider_result.accepted)
            detail = "Simulated execution completed." if succeeded else provider_result.status
        except Exception as exc:
            succeeded = False
            provider_result = None
            detail = str(exc)

        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            existing_execution = await repo.get_execution_by_idempotency(tenant_id, idempotency_key)
            if existing_execution is None:
                raise NotFoundError(f"execution {idempotency_key} is not in tenant scope")
            execution = existing_execution
            if succeeded:
                result = provider_result.result if provider_result is not None else {}
                await repo.update_execution(
                    tenant_id,
                    execution.id,
                    status=ExecutionStatus.SUCCEEDED,
                    completed_at=datetime.now(UTC),
                    external_reference=(
                        provider_result.external_reference if provider_result is not None else None
                    ),
                    result=result,
                )
                action = await repo.get_proposed_action(tenant_id, action_uuid)
                if action is not None:
                    await self._apply_simulated_update(repo, action, execution.id)
                await repo.create_audit_log(
                    tenant_id,
                    event_type="action_executed",
                    entity_type="execution",
                    entity_id=execution.id,
                    actor_user_id=_request_user_id(request),
                    details={"proposed_action_id": str(action_uuid), "status": "succeeded"},
                )
                return ExecutionOutcome(
                    status="succeeded",
                    execution_id=str(execution.id),
                    detail=detail,
                )
            await repo.update_execution(
                tenant_id,
                execution.id,
                status=ExecutionStatus.FAILED,
                completed_at=datetime.now(UTC),
                error=detail,
            )
            await repo.create_audit_log(
                tenant_id,
                event_type="action_execution_failed",
                entity_type="execution",
                entity_id=execution.id,
                actor_user_id=_request_user_id(request),
                details={"proposed_action_id": str(action_uuid)},
            )
            return ExecutionOutcome(status="failed", execution_id=str(execution.id), detail=detail)

    async def verify(
        self,
        request: GraphRequest,
        action_ids: Sequence[str],
    ) -> VerificationOutcome:
        tenant_id = _uuid(request.tenant_id, "tenant_id")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            for action_id in action_ids:
                key = f"execution:{request.request_id}:{action_id}"
                execution = await repo.get_execution_by_idempotency(tenant_id, key)
                if execution is None or execution.status is not ExecutionStatus.SUCCEEDED:
                    return VerificationOutcome(False, f"Execution for {action_id} is not complete.")
                action = await repo.get_proposed_action(tenant_id, _uuid(action_id, "action_id"))
                if action is None:
                    return VerificationOutcome(False, f"Action {action_id} is not in tenant scope.")
                if action.target_item_id is not None:
                    item = await repo.get_trip_item(tenant_id, action.target_item_id)
                    if item is None:
                        return VerificationOutcome(
                            False, f"Target item {action.target_item_id} is missing."
                        )
                    metadata = item.metadata_json if isinstance(item.metadata_json, Mapping) else {}
                    marker = metadata.get("last_simulated_action")
                    if marker != str(action.id):
                        return VerificationOutcome(
                            False, f"Target item {action.target_item_id} was not updated."
                        )
        return VerificationOutcome(True, "Canonical trip item updates verified.")

    async def persist(self, state: Mapping[str, object]) -> None:
        tenant_id = _uuid(state.get("tenant_id"), "tenant_id")
        request_id = str(state.get("request_id") or "request")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            event_id = _maybe_uuid(state.get("event_id"))
            if event_id is not None:
                await repo.mark_external_event(
                    tenant_id,
                    event_id,
                    status=EventProcessingStatus.PROCESSED,
                    graph_thread_id=str(state.get("thread_id") or "") or None,
                )
            audit_id = uuid5(NAMESPACE_URL, f"vayca:audit:{tenant_id}:{request_id}")
            session = uow.session
            if session is None:
                raise RuntimeError("unit of work has not been entered")
            existing = await session.execute(select(AuditLog).where(AuditLog.id == audit_id))
            if existing.scalar_one_or_none() is None:
                await repo.create_audit_log(
                    tenant_id,
                    event_type="graph_persisted",
                    entity_type="request",
                    entity_id=_maybe_uuid(request_id),
                    actor_user_id=_maybe_uuid(state.get("user_id")),
                    details={
                        "status": str(state.get("status") or "completed"),
                        "proposed_action_ids": _state_ids(state.get("proposed_action_ids")),
                    },
                    audit_id=audit_id,
                )

    async def respond(self, state: Mapping[str, object]) -> str:
        error = state.get("error_code")
        if error:
            text = (
                "I saved your approval, but the action outcome is uncertain. "
                "Please check your itinerary before trying again."
                if error == "execution_requires_review"
                else f"I couldn't complete this request ({error})."
            )
            await self._send_response(state, text)
            return text
        if state.get("approval_response") == "rejected":
            text = "No changes were made; approval was rejected."
            await self._send_response(state, text)
            return text
        affected_ids = state.get("affected_item_ids")
        if not isinstance(affected_ids, (list, tuple)) or not affected_ids:
            text = (
                "I haven't matched this message to an affected flight yet. "
                "Tell me the flight number and what changed, or ask “show my trip”."
            )
        else:
            changed = (
                state.get("disruption_summary") or state.get("request_text") or "the itinerary"
            )
            affected = [str(value) for value in affected_ids]
            recommendations = ["Review the proposed itinerary actions"]
            if state.get("execution_status") == "succeeded":
                recommendations = ["Simulated updates were applied to the itinerary"]
            text = self.formatter.format(
                changed=changed,
                affected=affected,
                recommendations=recommendations,
                approval_required=state.get("approval_response") != "approved"
                and state.get("policy_decision") == PolicyDecisionType.REQUIRE_APPROVAL.value,
                approval_reason=str(state.get("policy_reason") or "") or None,
            )
        await self._send_response(state, text)
        return text

    async def persist_message(
        self,
        envelope: Any,
        *,
        thread_id: str,
    ) -> tuple[Any, bool]:
        """Persist one normalized message and return ``(row, inserted)``."""

        tenant_id = _uuid(envelope.tenant_id, "tenant_id")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            if (
                envelope.user_id is not None
                and await repo.get_user(tenant_id, envelope.user_id) is None
            ):
                raise TenantScopeError(f"user {envelope.user_id} is not in tenant scope")
            session = _session(uow)
            existing_result = await session.execute(
                select(Message).where(
                    Message.tenant_id == tenant_id,
                    Message.provider == envelope.provider,
                    Message.external_message_id == envelope.external_message_id,
                )
            )
            existing = existing_result.scalar_one_or_none()
            if existing is not None:
                if existing.sender_user_id != envelope.user_id:
                    raise TenantScopeError("message is not in user scope")
                return existing, False
            metadata = envelope.metadata if isinstance(envelope.metadata, Mapping) else {}
            conversation_id = _maybe_uuid(metadata.get("conversation_id"))
            conversation = (
                await repo.get_conversation(tenant_id, conversation_id)
                if conversation_id is not None
                else None
            )
            if conversation_id is not None and (
                conversation is None
                or conversation.owner_user_id != envelope.user_id
                or conversation.status != "active"
            ):
                raise TenantScopeError("conversation is not in user scope")
            external_thread_id = envelope.external_thread_id or thread_id
            if conversation is None and external_thread_id:
                conversation = await repo.find_conversation_by_thread(
                    tenant_id,
                    owner_user_id=envelope.user_id,
                    provider=envelope.provider,
                    channel=envelope.channel,
                    external_thread_id=external_thread_id,
                )
            if conversation is None:
                reply_to_id = metadata.get("reply_to_id")
                if isinstance(reply_to_id, str) and reply_to_id.strip():
                    conversation = await repo.find_conversation_by_reply(
                        tenant_id,
                        owner_user_id=envelope.user_id,
                        provider=envelope.provider,
                        channel=envelope.channel,
                        reply_to_id=reply_to_id,
                    )
            sender_phone = None
            if envelope.provider == "whatsapp" and envelope.channel is Channel.WHATSAPP:
                from .channel_linking import phone_identities, phone_number

                try:
                    sender_phone = phone_number(envelope.sender)
                except ValueError:
                    sender_phone = None
            if conversation is not None and sender_phone is not None:
                # Keep the conversation row and phone advisory locks in one order.
                conversation = await session.scalar(
                    select(Conversation)
                    .where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.id == conversation.id,
                        Conversation.owner_user_id == envelope.user_id,
                        Conversation.provider == envelope.provider,
                        Conversation.channel == envelope.channel,
                        Conversation.status == "active",
                    )
                    .with_for_update()
                )
                if conversation is None:
                    raise TenantScopeError("conversation is not in user scope")
                identities = await phone_identities(session, tenant_id, sender_phone)
                if len(identities) > 1 or (
                    identities and identities[0].user_id != envelope.user_id
                ):
                    raise TenantScopeError("WhatsApp sender binding changed; retry the webhook")
            elif conversation is None and sender_phone is not None:
                identities = await phone_identities(session, tenant_id, sender_phone)
                if len(identities) > 1 or (
                    identities and identities[0].user_id != envelope.user_id
                ):
                    raise TenantScopeError("WhatsApp sender binding changed; retry the webhook")
            channel_identity_id = _maybe_uuid(metadata.get("channel_identity_id"))
            if channel_identity_id is not None:
                identity = await repo.get_channel_identity(tenant_id, channel_identity_id)
                if identity is None or identity.user_id != envelope.user_id:
                    raise TenantScopeError("channel identity is not in user scope")
            if conversation is None:
                conversation = await repo.create_conversation(
                    tenant_id,
                    owner_user_id=envelope.user_id,
                    channel_identity_id=channel_identity_id,
                    provider=envelope.provider,
                    channel=envelope.channel,
                    external_thread_id=external_thread_id,
                    metadata={"graph_thread_id": thread_id},
                )
            elif conversation.owner_user_id != envelope.user_id:
                raise TenantScopeError("conversation is not in user scope")
            if conversation.channel_identity_id is None:
                if channel_identity_id is not None:
                    conversation.channel_identity_id = channel_identity_id
                    conversation.updated_at = datetime.now(UTC)
            row = await repo.append_message(
                tenant_id,
                conversation_id=conversation.id,
                sender=envelope.sender,
                direction="inbound",
                provider=envelope.provider,
                channel=envelope.channel,
                external_message_id=envelope.external_message_id,
                external_thread_id=envelope.external_thread_id,
                sender_user_id=envelope.user_id,
                recipients=envelope.recipients,
                text=envelope.text,
                attachments=[
                    attachment.model_dump(mode="json") for attachment in envelope.attachments
                ],
                metadata=dict(metadata),
                occurred_at=envelope.timestamp,
                message_id=envelope.envelope_id,
            )
            return row, True

    async def owned_attachment(
        self, tenant_id: UUID, user_id: UUID, attachment_id: UUID
    ) -> MessageAttachment:
        """Resolve only server-captured attachments owned by this principal."""
        async with self._unit_of_work() as uow:
            messages = (
                (
                    await _session(uow).execute(
                        select(Message)
                        .join(
                            Conversation,
                            (Conversation.id == Message.conversation_id)
                            & (Conversation.tenant_id == Message.tenant_id),
                        )
                        .where(
                            Message.tenant_id == tenant_id,
                            Message.sender_user_id == user_id,
                            Conversation.owner_user_id == user_id,
                            Message.attachments.cast(JSONB).contains(
                                [{"attachment_id": str(attachment_id)}]
                            ),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for message in messages:
                for value in message.attachments:
                    if value.get("attachment_id") == str(attachment_id) and value.get(
                        "storage_key"
                    ):
                        return MessageAttachment.model_validate(value)
        raise NotFoundError("attachment is not in user scope")

    async def record_attachment_extraction(
        self,
        envelope: Any,
        message_id: UUID,
        attachment_index: int,
        attachment: MessageAttachment,
        extraction: ReservationExtraction,
        *,
        segment_index: int = 0,
        document_passenger_names: Sequence[str] = (),
        journey_origin_airport: str | None = None,
        journey_destination_airport: str | None = None,
        journey_starts_on: date | None = None,
        journey_ends_on: date | None = None,
        provider_observation: FlightObservation | None = None,
        enrichment_status: str = "not_attempted",
        selected_trip_id: UUID | None = None,
        separate_trip: bool = False,
    ) -> Mapping[str, object]:
        """Store private attachment metadata and a reviewable flight draft."""

        tenant_id = _uuid(envelope.tenant_id, "tenant_id")
        user_id = _uuid(envelope.user_id, "user_id")
        extraction_json = extraction.model_dump(mode="json")
        if attachment_index < 0 or segment_index < 0:
            raise ValueError("attachment and segment indexes must be non-negative")
        receipt_key = f"{attachment_index}:{segment_index}"
        request = {
            "extraction": extraction_json,
            "attachment": attachment.model_dump(mode="json"),
            "passengers": list(document_passenger_names),
            "journey": [
                journey_origin_airport,
                journey_destination_airport,
                str(journey_starts_on),
                str(journey_ends_on),
            ],
            "selected_trip_id": str(selected_trip_id),
            "separate_trip": separate_trip,
            "provider_observation": provider_observation.model_dump(mode="json")
            if provider_observation
            else None,
            "enrichment_status": enrichment_status,
        }
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            message = (
                await _session(uow).execute(
                    select(Message)
                    .where(
                        Message.tenant_id == tenant_id,
                        Message.id == message_id,
                        Message.sender_user_id == user_id,
                    )
                    .with_for_update()
                )
            ).scalar_one()
            work = await check_inbox_claim(uow.session)

            def checkpoint_assignment(result):
                assignment = work.result.get("assignment") if work is not None else None
                if assignment and (
                    assignment["message_id"] == str(message_id)
                    and assignment["attachment_index"] == attachment_index
                    and assignment["segment_index"] == segment_index
                ):
                    work.result = {**work.result, "assignment": {**assignment, "result": result}}
                return result

            previous = (message.metadata_json or {}).get("extraction_receipts", {}).get(receipt_key)
            if (
                previous
                and previous["request"] == request
                and (
                    previous["result"].get("trip_id") or extraction.kind is not TripItemKind.FLIGHT
                )
            ):
                return checkpoint_assignment(previous["result"])

            def finish(result):
                metadata = dict(message.metadata_json or {})
                receipts = dict(metadata.get("extraction_receipts") or {})
                receipts[receipt_key] = {"request": request, "result": result, "position": position}
                metadata["extraction_receipts"] = receipts
                message.metadata_json = metadata
                return checkpoint_assignment(result)

            attachments = list(message.attachments or [])
            while len(attachments) <= attachment_index:
                attachments.append({})
            attachments[attachment_index] = attachment.model_dump(mode="json")
            message.attachments = attachments
            metadata = dict(message.metadata_json or {})
            previous_context = metadata.get("pending_trip_assignment", {}).get("context", {})
            journey_origin_airport = journey_origin_airport or previous_context.get(
                "journey_origin_airport"
            )
            journey_destination_airport = journey_destination_airport or previous_context.get(
                "journey_destination_airport"
            )
            journey_starts_on = journey_starts_on or (
                date.fromisoformat(previous_context["journey_starts_on"])
                if previous_context.get("journey_starts_on")
                else None
            )
            journey_ends_on = journey_ends_on or (
                date.fromisoformat(previous_context["journey_ends_on"])
                if previous_context.get("journey_ends_on")
                else None
            )
            assignment_context = {
                "journey_origin_airport": journey_origin_airport,
                "journey_destination_airport": journey_destination_airport,
                "journey_starts_on": journey_starts_on.isoformat() if journey_starts_on else None,
                "journey_ends_on": journey_ends_on.isoformat() if journey_ends_on else None,
            }
            extractions = list(metadata.get("reservation_extractions") or [])
            position = previous["position"] if previous else len(extractions)
            if position == len(extractions):
                extractions.append(extraction_json)
            else:
                extractions[position] = extraction_json
            metadata["reservation_extractions"] = extractions
            message.metadata_json = metadata

            if extraction.kind is not TripItemKind.FLIGHT:
                return finish({"stored": True, "trip_id": None, "trip_item_id": None})

            ignored = metadata.get("ignored_trip_assignment")
            if (
                isinstance(ignored, Mapping)
                and ignored.get("attachment_index") == attachment_index
                and ignored.get("segment_index") == segment_index
                and (
                    not ignored.get("external_id")
                    or ignored.get("external_id") == extraction.external_id
                )
            ):
                metadata.pop("pending_trip_assignment", None)
                message.metadata_json = metadata
                return finish(
                    {"stored": True, "trip_id": None, "trip_item_id": None, "ignored": True}
                )

            travel_date = (
                journey_starts_on
                or extraction.departure_date
                or (
                    local_airport_date(extraction.starts_at, extraction.departure_airport)
                    if extraction.starts_at is not None
                    else None
                )
            )
            journey_origin = journey_origin_airport or extraction.departure_airport
            journey_destination = journey_destination_airport or extraction.arrival_airport
            if (
                journey_destination == journey_origin
                and extraction.arrival_airport != journey_origin
            ):
                journey_destination = extraction.arrival_airport
            destination = airport_city(journey_destination) or journey_destination
            trips = await repo.list_trips(tenant_id, owner_user_id=user_id)
            trip = next(
                (candidate for candidate in trips if candidate.id == selected_trip_id), None
            )
            if selected_trip_id is not None and trip is None:
                raise TenantScopeError("selected trip is not owned by this sender")
            if trip is None and not separate_trip:
                same_attachment_trip_id = next(
                    (
                        receipt.get("result", {}).get("trip_id")
                        for key, receipt in (metadata.get("extraction_receipts") or {}).items()
                        if key.startswith(f"{attachment_index}:")
                        and key != receipt_key
                        and isinstance(receipt, Mapping)
                        and isinstance(receipt.get("result"), Mapping)
                        and receipt.get("result", {}).get("trip_id")
                    ),
                    None,
                )
                trip = next(
                    (
                        candidate
                        for candidate in trips
                        if str(candidate.id) == same_attachment_trip_id
                    ),
                    None,
                )
            if trip is None and not separate_trip:
                matches = []
                for candidate in trips:
                    items = await repo.list_trip_items(tenant_id, candidate.id)
                    inferred, reason = _infer_continuation_flight(extraction, items)
                    if any(_same_flight_item(item, extraction) for item in items) or any(
                        connected(inferred if reason else extraction, item) for item in items
                    ):
                        matches.append(candidate)
                if len(matches) == 1:
                    trip = matches[0]
                elif trips:
                    metadata["pending_trip_assignment"] = {
                        "context": assignment_context,
                        "extraction": extraction_json,
                        "attachment_index": attachment_index,
                        "segment_index": segment_index,
                        "candidate_ids": [str(candidate.id) for candidate in trips],
                    }
                    message.metadata_json = metadata
                    return finish(
                        {
                            "stored": True,
                            "trip_id": None,
                            "trip_item_id": None,
                            "needs_confirmation": True,
                        }
                    )
            inference_reason: str | None = None
            if (
                trip is not None
                and extraction.departure_date is None
                and extraction.starts_at is None
            ):
                existing_items = await repo.list_trip_items(tenant_id, trip.id)
                extraction, inference_reason = _infer_continuation_flight(
                    extraction, existing_items
                )
                if extraction.departure_date is not None:
                    travel_date = extraction.departure_date
                if inference_reason:
                    extractions[position] = extraction.model_dump(mode="json")
                    message.metadata_json = metadata
            if trip is None:
                if travel_date is None:
                    metadata["pending_trip_assignment"] = {
                        "context": assignment_context,
                        "extraction": extraction_json,
                        "attachment_index": attachment_index,
                        "segment_index": segment_index,
                        "candidate_ids": [],
                    }
                    message.metadata_json = metadata
                    return finish({"stored": True, "trip_id": None, "trip_item_id": None})
                end_date = journey_ends_on or (
                    local_airport_date(extraction.ends_at, extraction.arrival_airport)
                    if extraction.ends_at is not None
                    else travel_date
                )
                route = " → ".join(
                    value
                    for value in (
                        journey_origin,
                        journey_destination,
                    )
                    if value
                )
                trip_id = uuid5(
                    NAMESPACE_URL,
                    f"vayca:attachment-trip:{tenant_id}:{message_id}:{attachment_index}:{segment_index}",
                )
                trip = await repo.create_trip(
                    tenant_id,
                    owner_user_id=user_id,
                    name=f"{route or extraction.title or 'Imported flight'} trip",
                    destination=destination,
                    starts_on=travel_date,
                    ends_on=max(travel_date, end_date),
                    status=(
                        TripStatus.ACTIVE
                        if travel_date <= datetime.now(UTC).date() <= end_date
                        else TripStatus.PLANNED
                    ),
                    trip_id=trip_id,
                )
            else:
                if travel_date is not None:
                    trip.starts_on = min(trip.starts_on, travel_date)
                    trip.ends_on = max(trip.ends_on, travel_date)
                if journey_ends_on is not None:
                    trip.ends_on = max(trip.ends_on, journey_ends_on)
                elif extraction.ends_at is not None:
                    trip.ends_on = max(
                        trip.ends_on,
                        local_airport_date(extraction.ends_at, extraction.arrival_airport),
                    )
                if (
                    selected_trip_id is None
                    and journey_destination_airport
                    and trip.destination == journey_destination_airport
                    and destination != journey_destination_airport
                ):
                    trip.destination = destination
                    if trip.name == (
                        f"{journey_origin_airport} → {journey_destination_airport} trip"
                    ):
                        trip.name = f"{journey_origin} → {journey_destination} trip"
                trip.updated_at = datetime.now(UTC)

            item_id = uuid5(
                NAMESPACE_URL,
                "vayca:attachment-item:"
                f"{tenant_id}:{message_id}:{attachment_index}:{segment_index}",
            )
            item = await repo.get_trip_item(tenant_id, item_id)
            if item is None and extraction.external_id:
                existing_items = await repo.list_trip_items(tenant_id, trip.id)
                item = next(
                    (
                        candidate
                        for candidate in existing_items
                        if _same_flight_item(
                            candidate,
                            extraction,
                            date_was_inferred=bool(inference_reason),
                        )
                    ),
                    None,
                )
            item_metadata = {
                "arrival_airport": extraction.arrival_airport,
                "departure_airport": extraction.departure_airport,
                "departure_date": (
                    extraction.departure_date.isoformat()
                    if extraction.departure_date is not None
                    else None
                ),
                "departure_time_local": extraction.departure_time_local,
                "arrival_time_local": extraction.arrival_time_local,
                "passenger_names": extraction.passenger_names,
                "document_passenger_names": list(document_passenger_names),
                "journey_origin_airport": journey_origin_airport,
                "journey_destination_airport": journey_destination_airport,
                "journey_starts_on": (journey_starts_on.isoformat() if journey_starts_on else None),
                "journey_ends_on": (journey_ends_on.isoformat() if journey_ends_on else None),
                "review_status": "pending",
                "source_message_id": str(message_id),
                "source_attachment_index": attachment_index,
                "source_segment_index": segment_index,
                "extraction_confidence": extraction.confidence,
                "extraction_method": extraction.extraction_method,
                "enrichment_status": enrichment_status,
                "provider_observation": (
                    provider_observation.model_dump(mode="json")
                    if provider_observation is not None
                    else None
                ),
            }
            if inference_reason:
                item_metadata.update(
                    {
                        "date_inferred": True,
                        "date_inference_reason": inference_reason,
                    }
                )
            item_metadata = {
                key: value for key, value in item_metadata.items() if value is not None
            }
            if item is None:
                item = await repo.create_trip_item(
                    tenant_id,
                    trip_id=trip.id,
                    kind=TripItemKind.FLIGHT,
                    title=extraction.title or extraction.external_id or "Imported flight",
                    starts_at=extraction.starts_at,
                    ends_at=extraction.ends_at,
                    location=extraction.departure_airport,
                    provider=extraction.provider,
                    external_id=extraction.external_id,
                    confirmation_code=extraction.confirmation_code,
                    metadata=item_metadata,
                    item_id=item_id,
                )
                passenger_names = extraction.passenger_names or list(document_passenger_names)
                for passenger_name in passenger_names:
                    traveler, _ = await repo.get_or_create_trip_traveler(
                        tenant_id,
                        trip_id=trip.id,
                        display_name=passenger_name,
                        metadata={
                            "review_status": "pending",
                            "source_message_id": str(message_id),
                        },
                    )
                    await repo.link_trip_item_traveler(
                        tenant_id,
                        trip_id=trip.id,
                        trip_item_id=item.id,
                        traveler_id=traveler.id,
                        metadata={"source_message_id": str(message_id)},
                    )
                provider_name = getattr(
                    getattr(self.provider_registry, "flight", None), "name", "fake"
                )
                now = datetime.now(UTC)
                if (
                    provider_name != "fake"
                    and extraction.external_id
                    and extraction.starts_at
                    and now - timedelta(hours=6)
                    <= extraction.starts_at
                    <= now + timedelta(days=365)
                ):
                    local_date = extraction.departure_date or local_airport_date(
                        extraction.starts_at, extraction.departure_airport
                    )
                    await repo.create_monitoring_subscription(
                        tenant_id,
                        provider=provider_name,
                        subject=f"{extraction.external_id}#{local_date.isoformat()}",
                        trip_id=trip.id,
                        user_id=user_id,
                        next_check_at=now,
                        metadata={
                            "trip_item_id": str(item.id),
                            "flight_number": extraction.external_id,
                            "departure_date": local_date.isoformat(),
                        },
                    )
                await repo.create_audit_log(
                    tenant_id,
                    event_type="flight_draft_extracted",
                    entity_type="trip_item",
                    entity_id=item.id,
                    actor_user_id=user_id,
                    details={"source_message_id": str(message_id)},
                )
            else:
                metadata = dict(item.metadata_json or {})
                metadata.update(
                    {
                        key: value
                        for key, value in {
                            "arrival_airport": extraction.arrival_airport,
                            "departure_airport": extraction.departure_airport,
                            "departure_time_local": extraction.departure_time_local,
                            "arrival_time_local": extraction.arrival_time_local,
                            "departure_date": (
                                extraction.departure_date.isoformat()
                                if extraction.departure_date is not None
                                else None
                            ),
                            "extraction_confidence": extraction.confidence,
                            "extraction_method": extraction.extraction_method,
                            "enrichment_status": enrichment_status,
                            "provider_observation": (
                                provider_observation.model_dump(mode="json")
                                if provider_observation is not None
                                else None
                            ),
                            "source_message_id": str(message_id),
                            "source_attachment_index": attachment_index,
                            "source_segment_index": segment_index,
                        }.items()
                        if value is not None
                    }
                )
                if inference_reason:
                    metadata.update(
                        {
                            "date_inferred": True,
                            "date_inference_reason": inference_reason,
                        }
                    )
                else:
                    metadata.pop("date_inferred", None)
                    metadata.pop("date_inference_reason", None)
                item.title = extraction.title or item.title
                item.starts_at = extraction.starts_at or item.starts_at
                item.ends_at = extraction.ends_at or item.ends_at
                item.location = extraction.departure_airport or item.location
                item.provider = extraction.provider or item.provider
                item.external_id = extraction.external_id or item.external_id
                item.confirmation_code = extraction.confirmation_code or item.confirmation_code
                item.metadata_json = metadata
                item.updated_at = datetime.now(UTC)
                await repo.create_audit_log(
                    tenant_id,
                    event_type="flight_draft_refreshed",
                    entity_type="trip_item",
                    entity_id=item.id,
                    actor_user_id=user_id,
                    details={"source_message_id": str(message_id)},
                )
            metadata = dict(message.metadata_json or {})
            metadata.pop("pending_trip_assignment", None)
            message.metadata_json = metadata
            await _reconcile_trip_connections(repo, tenant_id, trip)
            return finish({"stored": True, "trip_id": str(trip.id), "trip_item_id": str(item.id)})

    async def record_graph_failure(self, state: Mapping[str, object]) -> None:
        packet = state.get("failure_observation")
        tenant_id = _maybe_uuid(state.get("tenant_id"))
        if not isinstance(packet, Mapping) or tenant_id is None:
            return
        try:
            from vayca_agent.recommendation.failures import FailureObservation
            from vayca_agent.services.failure_recorder import record_failure

            observation = FailureObservation.model_validate(packet)
            payload = state.get("payload")
            payload = payload if isinstance(payload, Mapping) else {}
            await record_failure(
                self,
                tenant_id=tenant_id,
                user_id=_maybe_uuid(state.get("user_id")),
                trip_id=_maybe_uuid(state.get("trip_id")),
                run_id=payload.get("agent_run_id"),
                request_id=state.get("request_id"),
                observation=observation,
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "graph failure record unavailable",
                extra={"vayca_event": "failure_recording_failed"},
            )

    async def record_telemetry(self, envelope, event, **details):
        # Operational telemetry must not turn a successful user reply into a retry.
        try:
            async with self._unit_of_work() as uow:
                if event in {"turn_decision", "turn_dispatch"}:
                    run_id = _optional_uuid(details.get("run_id"))
                    if run_id is not None:
                        run = await uow.session.scalar(
                            select(AgentRun).where(
                                AgentRun.tenant_id == envelope.tenant_id,
                                AgentRun.id == run_id,
                                AgentRun.user_id == envelope.user_id,
                            )
                        )
                        if run is not None:
                            run.routing_decision = {
                                **(run.routing_decision or {}),
                                **(
                                    {"handler": details.get("handler")}
                                    if event == "turn_dispatch"
                                    else {
                                        "route": details.get("route"),
                                        "reason_codes": list(details.get("reason_codes") or []),
                                        "pending_question": details.get("pending_question"),
                                        "selected_trip_id": details.get("selected_trip_id"),
                                        "superseded": bool(details.get("superseded", False)),
                                        "active_flow_id": details.get("active_flow_id"),
                                        "flow_type": details.get("flow_type"),
                                    }
                                ),
                            }
                await _repo(uow).create_audit_log(
                    envelope.tenant_id,
                    actor_user_id=envelope.user_id,
                    event_type="agent." + event,
                    entity_type="message",
                    entity_id=envelope.envelope_id,
                    details={k: v for k, v in details.items() if k in _TELEMETRY_FIELDS},
                )
        except Exception:
            logging.getLogger(__name__).warning("", extra={"vayca_event": "telemetry_write_failed"})

    async def record_model_call(self, request, response, decision, error) -> None:
        if self.experience_store is None:
            return
        try:
            await self.experience_store.record_model_call(request, response, decision, error)
        except Exception:
            logging.getLogger(__name__).warning(
                "", extra={"vayca_event": "experience_model_call_write_failed"}
            )

    async def start_agent_run(self, envelope, *, task_type: str) -> UUID | None:
        if self.experience_store is None or envelope.user_id is None:
            return None
        metadata = envelope.metadata if isinstance(envelope.metadata, Mapping) else {}
        conversation_id = _optional_uuid(metadata.get("conversation_id"))
        request = ModelRequest(
            messages=[("human", envelope.text)],
            task_type=task_type,
            metadata={
                "constraint_count": metadata.get("constraint_count", 0),
                "tenant_id": str(envelope.tenant_id),
                "user_id": str(envelope.user_id),
                "prompt_version": metadata.get("prompt_version", "prompt-v1"),
                "policy_version": metadata.get("policy_version", "policy-v1"),
            },
        )
        complexity = (
            self.model_router.complexity(request).as_dict()
            if self.model_router is not None
            else None
        )
        return await self.experience_store.start_run(
            tenant_id=envelope.tenant_id,
            user_id=envelope.user_id,
            conversation_id=conversation_id,
            root_message_id=envelope.envelope_id,
            task_type=task_type,
            input_state={
                "text": envelope.text,
                "provider": envelope.provider,
                "channel": envelope.channel.value,
                "attachments": [
                    {"filename": item.filename, "content_type": item.content_type}
                    for item in envelope.attachments
                ],
            },
            complexity=complexity,
            prompt_version=str(metadata.get("prompt_version", "prompt-v1")),
            policy_version=str(metadata.get("policy_version", "policy-v1")),
        )

    async def finish_agent_run(
        self, envelope, run_id: UUID | None, *, status: str, text: str | None
    ):
        if self.experience_store is None or envelope.user_id is None or run_id is None:
            return
        try:
            await self.experience_store.finish_run(
                envelope.tenant_id, envelope.user_id, run_id, status=status, response_text=text
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "", extra={"vayca_event": "experience_run_write_failed"}
            )

    async def get_agent_run(self, tenant_id: UUID, user_id: UUID, run_id: UUID):
        if self.experience_store is None:
            return None
        return await self.experience_store.get_run(tenant_id, user_id, run_id)

    async def get_agent_metrics(self, tenant_id: UUID, user_id: UUID, limit: int = 1000):
        if self.experience_store is None:
            return {"model_calls": 0, "success_rate": 0.0, "escalation_rate": 0.0}
        return await self.experience_store.metrics(tenant_id, user_id, limit)

    async def get_telemetry(self, tenant_id, user_id, limit=50):
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            if await repo.get_user(tenant_id, user_id) is None:
                raise TenantScopeError("user is not in tenant scope")
            rows = (
                (
                    await repo.session.execute(
                        select(AuditLog)
                        .where(
                            AuditLog.tenant_id == tenant_id,
                            AuditLog.actor_user_id == user_id,
                            AuditLog.event_type.startswith("agent."),
                        )
                        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            deliveries = await repo.session.scalars(
                select(OutboundDelivery)
                .where(
                    OutboundDelivery.tenant_id == tenant_id,
                    OutboundDelivery.user_id == user_id,
                )
                .order_by(OutboundDelivery.created_at.desc(), OutboundDelivery.id.desc())
                .limit(limit)
            )
            # No raw conversation, extracted document text, model output, or recipient data.
            inbox = await repo.session.scalars(
                select(InboundWork)
                .where(InboundWork.tenant_id == tenant_id, InboundWork.user_id == user_id)
                .order_by(InboundWork.created_at.desc(), InboundWork.id.desc())
                .limit(limit)
            )
            return {
                "events": [
                    {
                        "id": str(row.id),
                        "at": row.created_at.isoformat(),
                        "event": row.event_type,
                        "message_id": str(row.entity_id),
                        "details": {k: v for k, v in row.details.items() if k in _TELEMETRY_FIELDS},
                    }
                    for row in rows
                ],
                "deliveries": [
                    {
                        "id": str(row.id),
                        "status": row.status,
                        "attempts": row.attempts,
                        "updated_at": row.updated_at.isoformat(),
                        "error_code": row.last_error_code,
                    }
                    for row in deliveries
                ],
                "inbox": [
                    {
                        "id": str(row.id),
                        "status": row.status,
                        "stage": row.stage,
                        "attempts": row.attempts,
                        "error_code": row.error_code,
                        "updated_at": row.updated_at.isoformat(),
                    }
                    for row in inbox
                ],
            }

    async def learn_from_message(self, envelope):
        from .conversation_learning import learning_candidate, memory_question, suggest_memory

        if self.learning_model is None or not learning_candidate(envelope.text):
            return None
        async with self._unit_of_work() as uow:
            conversation = await _repo(uow).find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
            if conversation is None or conversation.owner_user_id != envelope.user_id:
                return None
            revision = conversation.updated_at
        started = monotonic()
        try:
            suggestion, tokens = await suggest_memory(
                self.learning_model,
                envelope.text,
                router=self.model_router,
                metadata={
                    "tenant_id": str(envelope.tenant_id),
                    "user_id": str(envelope.user_id),
                    "run_id": envelope.metadata.get("agent_run_id"),
                },
            )
        except Exception:
            await self.record_telemetry(
                envelope,
                "learning",
                status="failed",
                duration_ms=int((monotonic() - started) * 1000),
            )
            return "I couldn't check that preference right now. You can say “remember that …”."
        await self.record_telemetry(
            envelope,
            "learning",
            status="proposed" if suggestion else "no_suggestion",
            duration_ms=int((monotonic() - started) * 1000),
            **tokens,
        )
        if not suggestion:
            return None
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            conversation = await repo.find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
            if conversation is None or conversation.owner_user_id != envelope.user_id:
                return None
            await repo.session.refresh(conversation, with_for_update=True)
            if conversation.updated_at != revision:
                return None  # A newer message/correction takes priority over this suggestion.
            suggestion.update(
                id=str(uuid4()),
                source_message_id=str(envelope.envelope_id),
                expires_at=(datetime.now(UTC) + timedelta(hours=24)).isoformat(),
            )
            conversation.metadata_json = {
                **conversation.metadata_json,
                "pending_memory": suggestion,
            }
            return await queue_reply(
                self,
                repo,
                envelope,
                memory_question(suggestion),
                choices=[
                    {"id": f"vayca:memory:{suggestion['id']}:yes", "title": "Save"},
                    {"id": f"vayca:memory:{suggestion['id']}:no", "title": "Don't save"},
                ],
            )

    async def send_message_text(self, envelope: Any, text: str) -> None:
        started = monotonic()
        try:
            delivery_status = await self._send_message_text(envelope, text)
        except Exception as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            await self.record_telemetry(
                envelope,
                "delivery",
                status="failed",
                http_status=code if type(code) is int else None,
                duration_ms=int((monotonic() - started) * 1000),
            )
            raise
        await self.record_telemetry(
            envelope,
            "delivery",
            status=delivery_status or "not_sent",
            duration_ms=int((monotonic() - started) * 1000),
        )

    async def _queue_onboarding(self, repo, envelope, conversation):
        from .outbox import enqueue

        token = str(uuid4())
        message = OutboundMessage(
            tenant_id=envelope.tenant_id,
            channel=envelope.channel,
            recipient=envelope.sender,
            text=(
                "Hi, I'm Vayca, your travel assistant. I can recommend places, plan a trip, "
                "save ideas for future trips, and organize booking photos into your itinerary. "
                "Use the setup form to tell me what you enjoy and how you like to travel."
            ),
            metadata={"whatsapp_flow": {"id": self.onboarding_flow_id, "token": token}},
        )
        delivery, inserted = await enqueue(
            repo,
            "whatsapp",
            message,
            key=f"onboarding:{envelope.external_message_id}",
            user_id=envelope.user_id,
        )
        if inserted:
            conversation.metadata_json = {
                **conversation.metadata_json,
                "onboarding_flow_token": token,
                "onboarding_flow_expires_at": (datetime.now(UTC) + timedelta(hours=24)).isoformat(),
            }
        return OutboundMessage.model_validate(delivery.message)

    async def _send_message_text(self, envelope: Any, text: str) -> str:
        """Send a provider-neutral direct reply for attachment intake."""

        if (
            self.onboarding_flow_id
            and envelope.channel is Channel.WHATSAPP
            and text.startswith("Hi, I'm Vayca")
        ):
            message = None
            async with self._unit_of_work() as uow:
                conversation = await _repo(uow).find_conversation_by_thread(
                    envelope.tenant_id,
                    owner_user_id=envelope.user_id,
                    provider=envelope.provider,
                    channel=envelope.channel,
                    external_thread_id=envelope.external_thread_id,
                )
                if conversation is None or conversation.owner_user_id != envelope.user_id:
                    raise TenantScopeError("conversation is not owned by sender")
                await uow.session.refresh(conversation, with_for_update=True)
                if not conversation.metadata_json.get("onboarding_completed"):
                    message = await self._queue_onboarding(uow.repo, envelope, conversation)
            if message is not None:
                # Reuse the committed intent; replay must not replace or reactivate its Flow token.
                return await self.send_outbound(
                    "whatsapp",
                    message,
                    key=f"onboarding:{envelope.external_message_id}",
                    user_id=envelope.user_id,
                )
        payload = dict(envelope.metadata or {})
        payload.setdefault("sender", envelope.sender)
        payload.setdefault("channel", envelope.channel.value)
        payload.setdefault("channel_adapter", envelope.provider)
        payload.setdefault("thread_id", envelope.external_thread_id)
        choices = await self._whatsapp_choices(envelope, text)
        cta = None
        if (
            envelope.channel is Channel.WHATSAPP or envelope.provider == "private-api"
        ) and not choices:
            from .plan_conversation import itinerary_button

            text, cta = itinerary_button(text, self.itinerary_base_url)
        if choices:
            text = text.replace(
                "Reply “new trip” or “trip 1” (using the list above).", "Tap an option below."
            ).replace("Reply “trip 1”, for example.", "Tap a trip below.")
        return await self._send_response(
            {
                "request_id": str(payload.get("request_id") or envelope.external_message_id),
                "tenant_id": str(envelope.tenant_id),
                "user_id": str(envelope.user_id) if envelope.user_id else "",
                "payload": payload,
            },
            text,
            choices=choices,
            cta=cta,
        )

    async def _start_text_onboarding(self, repo, envelope, conversation, metadata):
        metadata["onboarding_step"] = "interests"
        conversation.metadata_json = metadata
        return await queue_reply(
            self,
            repo,
            envelope,
            "Hi, I'm Vayca. I can give recommendations, plan trips day by day, save ideas "
            "for future trips, and organize booking photos into your itinerary.\n\n"
            + _onboarding_question("interests"),
            choices=_ONBOARDING_INTEREST_CHOICES,
        )

    async def _text_onboarding_reply(self, repo, envelope, conversation, metadata):
        step = metadata.get("onboarding_step")
        if step not in {"interests", "pace"}:
            return None
        if "flow_response" in envelope.metadata:
            return None
        clicked = envelope.metadata.get("interactive_reply_id")
        if isinstance(clicked, str) and clicked.startswith(("vayca:intent:", "vayca:plan:")):
            return None
        from .plan_conversation import plan_intent
        from .vision_boards import parse_command

        if plan_intent(envelope.text) in {"create", "recommend", "view", "edit", "replan"}:
            return None
        if parse_command(envelope.text) is not None:
            return None
        if re.search(r"\bhome(?: base| airport)?\b|\b(?:stop|unsubscribe)\b", envelope.text, re.I):
            return None

        if step == "interests":
            interest = _ONBOARDING_INTERESTS.get(str(clicked or ""))
            normalized = " ".join(envelope.text.casefold().split()).strip(".!?")
            if interest is None:
                if normalized in {"skip", "skip this", "no preference", "not sure"}:
                    interest = "no specific preference"
                elif not envelope.text.strip():
                    return await queue_reply(
                        self,
                        repo,
                        envelope,
                        _onboarding_question("interests"),
                        choices=_ONBOARDING_INTEREST_CHOICES,
                    )
                else:
                    interest = " ".join(envelope.text.split())
            if len(interest) > 500:
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    "Please keep your travel interests under 500 characters.",
                )
            await save_memory(repo, envelope, "travel_interests", interest)
            metadata["onboarding_step"] = "pace"
            conversation.metadata_json = metadata
            return await queue_reply(
                self,
                repo,
                envelope,
                _onboarding_question("pace"),
                choices=_ONBOARDING_PACE_CHOICES,
            )

        pace = _ONBOARDING_PACE_BY_ID.get(str(clicked or ""))
        normalized = " ".join(envelope.text.casefold().split()).strip(".!?")
        if pace is None:
            pace = _ONBOARDING_PACE_BY_TEXT.get(normalized)
        if pace is None and normalized not in {"skip", "skip this", "no preference", "not sure"}:
            return await queue_reply(
                self,
                repo,
                envelope,
                _onboarding_question("pace"),
                choices=_ONBOARDING_PACE_CHOICES,
            )
        if pace:
            await save_memory(repo, envelope, "travel_pace", pace)
        metadata.pop("onboarding_step", None)
        metadata["onboarding_completed"] = True
        conversation.metadata_json = metadata
        follow_up = _home_base_question(conversation, envelope.external_message_id)
        if follow_up is None:
            follow_up = _reminder_question(conversation, envelope.external_message_id)
        return await queue_reply(
            self,
            repo,
            envelope,
            "You're all set. I can recommend places, plan a trip, save ideas for future trips, "
            "and organize booking photos into your itinerary. Send a booking photo or ask me "
            "for anything you need." + (f"\n\n{follow_up}" if follow_up else ""),
            choices=_onboarding_action_choices(),
        )

    async def _whatsapp_choices(self, envelope: Any, text: str) -> list[dict[str, str]]:
        if (envelope.channel is not Channel.WHATSAPP and envelope.provider != "private-api") or len(
            text
        ) > 1024:
            return []
        if text.startswith("Review this "):
            from .plan_conversation import proposal_text

            async with self._unit_of_work() as uow:
                conversation = await _repo(uow).find_conversation_by_thread(
                    envelope.tenant_id,
                    owner_user_id=envelope.user_id,
                    provider=envelope.provider,
                    channel=envelope.channel,
                    external_thread_id=envelope.external_thread_id,
                )
                if conversation and conversation.owner_user_id == envelope.user_id:
                    pending = conversation.metadata_json.get("pending_plan")
                    if pending and proposal_text(pending) == text:
                        return [
                            {"id": f"vayca:plan:{pending['id']}:save", "title": "Save plan"},
                            {"id": f"vayca:plan:{pending['id']}:discard", "title": "Discard"},
                        ]
            return []
        if text.startswith("Should I remember your "):
            from .conversation_learning import memory_question

            async with self._unit_of_work() as uow:
                conversation = await _repo(uow).find_conversation_by_thread(
                    envelope.tenant_id,
                    owner_user_id=envelope.user_id,
                    provider=envelope.provider,
                    channel=envelope.channel,
                    external_thread_id=envelope.external_thread_id,
                )
                if conversation is None or conversation.owner_user_id != envelope.user_id:
                    return []
                pending = conversation.metadata_json.get("pending_memory")
                if pending and text == memory_question(pending):
                    return [
                        {"id": f"vayca:memory:{pending['id']}:yes", "title": "Save"},
                        {"id": f"vayca:memory:{pending['id']}:no", "title": "Don't save"},
                    ]
            return []
        assigning = "Is this a separate trip, or part of an existing one?" in text
        listing = "Your trips (by travel date):" in text or "Which trip" in text
        if not assigning and not listing:
            return []
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            trips = await repo.list_trips(envelope.tenant_id, owner_user_id=envelope.user_id)
            choices = []
            prefix = "vayca:trip:"
            if assigning:
                pending = await self._pending_trip_message(repo, envelope)
                if pending is None:
                    return []
                candidates = pending.metadata_json["pending_trip_assignment"]["candidate_ids"]
                trips = sorted(
                    (trip for trip in trips if str(trip.id) in candidates),
                    key=lambda trip: candidates.index(str(trip.id)),
                )
                prefix = f"vayca:join:{pending.id}:"
                choices.append({"id": f"vayca:new:{pending.id}", "title": "New trip"})
            for index, trip in enumerate(trips, 1):
                choices.append({"id": prefix + str(trip.id), "title": f"{index}. {trip.name}"[:20]})
            # ponytail: large/long lists retain text; paginate if users exceed ten choices.
            return choices if len(choices) <= 10 else []

    async def persist_event(
        self,
        event: Any,
        *,
        thread_id: str,
    ) -> tuple[Any, bool]:
        """Persist one external event using the repository's idempotent key."""

        tenant_id = _uuid(event.tenant_id, "tenant_id")
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            if event.user_id is not None and await repo.get_user(tenant_id, event.user_id) is None:
                raise TenantScopeError(f"user {event.user_id} is not in tenant scope")
            if event.trip_id is not None and event.user_id is not None:
                trip = await repo.get_trip(tenant_id, event.trip_id)
                if trip is None or trip.owner_user_id != event.user_id:
                    raise TenantScopeError("event trip is outside owner scope")
            row, inserted = await repo.record_external_event(
                tenant_id,
                event_type=event.event_type,
                source_provider=event.source_provider,
                external_event_id=event.external_event_id,
                payload=event.payload,
                trip_id=event.trip_id,
                user_id=event.user_id,
                graph_thread_id=thread_id,
                received_at=event.received_at,
                occurred_at=event.occurred_at,
            )
            if row.user_id != event.user_id or row.trip_id != event.trip_id:
                raise TenantScopeError("event source belongs to another owner or trip")
            work = await check_inbox_claim(uow.session)
            if work is not None:
                if work.tenant_id != tenant_id or work.user_id != event.user_id:
                    raise TenantScopeError("event is outside the active inbox owner scope")
                work.result = {**work.result, "event_id": str(row.id)}
            return row, inserted

    async def persist_webhook(
        self,
        *,
        tenant_id: UUID,
        provider: str,
        webhook_id: str,
        payload: Mapping[str, object],
    ) -> tuple[Any, bool]:
        """Persist one verified delivery before any graph work."""

        async with self._unit_of_work() as uow:
            return await _repo(uow).record_webhook_event(
                tenant_id,
                provider=provider,
                webhook_id=webhook_id,
                event_type=str(payload.get("event") or payload.get("type") or "") or None,
                payload=payload,
            )

    async def resolve_whatsapp_sender(self, envelope: Any) -> Any:
        """Bind a WhatsApp phone number to one stable user inside the tenant."""

        if envelope.channel is not Channel.WHATSAPP and envelope.provider.casefold() != "whatsapp":
            return envelope
        tenant_id = _uuid(envelope.tenant_id, "tenant_id")
        from .channel_linking import phone_identities, phone_number

        external_identity = phone_number(envelope.sender)
        raw_metadata = envelope.metadata if isinstance(envelope.metadata, Mapping) else {}
        sender_name = str(raw_metadata.get("sender_name") or "").strip() or external_identity
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            identities = await phone_identities(uow.session, tenant_id, external_identity)
            if len(identities) > 1:
                raise ValueError("Ambiguous legacy phone identities require review")
            identity = identities[0] if identities else None
            user_id = identity.user_id if identity is not None else None
            if user_id is None:
                user_id = uuid5(
                    NAMESPACE_URL,
                    f"vayca:whatsapp-user:{tenant_id}:{external_identity}",
                )
                await repo.get_or_create_user(
                    tenant_id,
                    user_id=user_id,
                    display_name=sender_name,
                )
            if identity is None:
                identity, _ = await repo.get_or_create_channel_identity(
                    tenant_id,
                    provider="whatsapp",
                    channel=Channel.WHATSAPP,
                    external_identity=external_identity,
                    user_id=user_id,
                    display_name=sender_name,
                    metadata={
                        "phone_number": external_identity,
                        "sender_name": sender_name,
                        "phone_number_id": raw_metadata.get("phone_number_id"),
                    },
                    identity_id=uuid5(
                        NAMESPACE_URL,
                        f"vayca:whatsapp-identity:{tenant_id}:{external_identity}",
                    ),
                )
            else:
                if identity.user_id is None:
                    identity.user_id = user_id
                if sender_name and not identity.display_name:
                    identity.display_name = sender_name
                identity_metadata = dict(identity.metadata_json or {})
                identity_metadata.update(
                    {
                        "phone_number": external_identity,
                        "sender_name": sender_name,
                        "phone_number_id": raw_metadata.get("phone_number_id"),
                    }
                )
                identity.metadata_json = identity_metadata
            resolved_metadata = dict(raw_metadata)
            resolved_metadata.update(
                {
                    "channel_identity_id": str(identity.id),
                    "phone_number": external_identity,
                    "sender_name": sender_name,
                }
            )
            resolved_user_id = identity.user_id or user_id
            user = await repo.get_user(tenant_id, resolved_user_id)
            if (
                user is not None
                and sender_name != external_identity
                and user.display_name == external_identity
            ):
                user.display_name = sender_name
        return envelope.model_copy(
            update={"user_id": resolved_user_id, "metadata": resolved_metadata}
        )

    async def get_trip(
        self,
        tenant_id: UUID,
        user_id: UUID,
        trip_id: UUID,
    ) -> dict[str, object] | None:
        """Return a tenant- and membership-scoped trip projection."""

        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            trip = await repo.get_trip(tenant_id, trip_id)
            if trip is None:
                return None
            shared_view = trip.owner_user_id != user_id
            from .social import trip_access

            access = await trip_access(repo, tenant_id, user_id, trip_id)
            items = await repo.list_trip_items(tenant_id, trip_id)
            dependencies = await repo.list_trip_dependencies(tenant_id, trip_id)
            travelers = await repo.list_trip_travelers(tenant_id, trip_id)
            traveler_assignments = await repo.list_trip_item_travelers(tenant_id, trip_id)
            session = _session(uow)
            action_result = await session.execute(
                select(ProposedAction)
                .where(
                    ProposedAction.tenant_id == tenant_id,
                    ProposedAction.trip_id == trip_id,
                )
                .order_by(ProposedAction.created_at)
            )
            actions = list(action_result.scalars())
            approval_result = await session.execute(
                select(Approval)
                .where(
                    Approval.tenant_id == tenant_id,
                    Approval.trip_id == trip_id,
                )
                .order_by(Approval.requested_at)
            )
            approvals = list(approval_result.scalars())
            action_ids = [action.id for action in actions]
            executions: list[Any] = []
            if action_ids:
                execution_result = await session.execute(
                    select(ExecutionRecord)
                    .where(
                        ExecutionRecord.tenant_id == tenant_id,
                        ExecutionRecord.proposed_action_id.in_(action_ids),
                    )
                    .order_by(ExecutionRecord.created_at)
                )
                executions = list(execution_result.scalars())
            trip_projection = _trip_projection(trip)
            owner = await repo.get_user(tenant_id, trip.owner_user_id)
            trip_projection["access_mode"] = access["mode"]
            trip_projection["owner_label"] = owner.display_name if shared_view and owner else None
            trip_projection["revision"] = itinerary_revision(items, trip).isoformat()
            items_projection = [_item_projection(item) for item in items]
            travelers_projection = [_traveler_projection(item) for item in travelers]
            if shared_view:
                _redact_shared_projection(
                    trip_projection,
                    items_projection,
                    travelers_projection,
                )
            return {
                "tenant_id": str(tenant_id),
                "user_id": str(user_id),
                "trip": trip_projection,
                "items": items_projection,
                "travelers": travelers_projection,
                "traveler_assignments": [
                    _traveler_assignment_projection(item) for item in traveler_assignments
                ],
                "dependencies": [_dependency_projection(item) for item in dependencies],
                "actions": []
                if shared_view
                else [_action_projection(action) for action in actions],
                "approvals": []
                if shared_view
                else [_approval_projection(approval) for approval in approvals],
                "executions": []
                if shared_view
                else [_execution_projection(execution) for execution in executions],
            }

    async def get_latest_trip(
        self,
        tenant_id: UUID,
        user_id: UUID,
    ) -> dict[str, object] | None:
        """Return only the caller's most recently updated trip."""

        async with self._unit_of_work() as uow:
            trips = await _repo(uow).list_trips(tenant_id, owner_user_id=user_id)
            latest = max(
                trips,
                key=lambda trip: getattr(
                    trip, "updated_at", getattr(trip, "created_at", datetime.min)
                ),
                default=None,
            )
            trip_id = latest.id if latest is not None else None
        return await self.get_trip(tenant_id, user_id, trip_id) if trip_id else None

    async def _pending_trip_message(
        self,
        repo,
        envelope: Any,
        *,
        message_ids: Sequence[UUID] | None = None,
    ):
        if message_ids is not None:
            return await repo.get_pending_trip_message(
                envelope.tenant_id,
                envelope.user_id,
                message_ids=message_ids,
            )

        conversation = await repo.find_conversation_by_thread(
            envelope.tenant_id,
            owner_user_id=envelope.user_id,
            provider=envelope.provider,
            channel=envelope.channel,
            external_thread_id=envelope.external_thread_id,
        )
        marker = (
            conversation.metadata_json.get("pending_trip_assignment_message_id")
            if conversation is not None
            else None
        )
        if marker:
            try:
                pending = await repo.get_pending_trip_message(
                    envelope.tenant_id,
                    envelope.user_id,
                    message_ids=[UUID(str(marker))],
                )
            except (TypeError, ValueError):
                pending = None
            if pending is not None and pending.conversation_id == conversation.id:
                return pending
            conversation_metadata = dict(conversation.metadata_json or {})
            conversation.metadata_json = {
                key: value
                for key, value in conversation_metadata.items()
                if key != "pending_trip_assignment_message_id"
            }
            return None
        return await repo.get_pending_trip_message(envelope.tenant_id, envelope.user_id)

    async def pending_trip_question(
        self,
        envelope: Any,
        *,
        repo=None,
        message_ids: Sequence[UUID] | None = None,
        activate: bool = False,
    ) -> str | None:
        if repo is None:
            async with self._unit_of_work() as uow:
                return await self._pending_trip_question(
                    _repo(uow),
                    envelope,
                    message_ids=message_ids,
                    activate=activate,
                )
        return await self._pending_trip_question(
            repo,
            envelope,
            message_ids=message_ids,
            activate=activate,
        )

    async def _pending_trip_question(
        self,
        repo,
        envelope: Any,
        *,
        message_ids: Sequence[UUID] | None = None,
        activate: bool = False,
    ) -> str | None:
        pending = await self._pending_trip_message(repo, envelope, message_ids=message_ids)
        if pending is None:
            return None
        draft = pending.metadata_json["pending_trip_assignment"]
        extraction = ReservationExtraction.model_validate(draft["extraction"])
        label = (
            f"{extraction.external_id or 'Flight'} · "
            f"{extraction.departure_airport or '?'} → {extraction.arrival_airport or '?'}"
        )
        conversation = None
        if activate:
            conversation = await repo.find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
            if conversation is not None and conversation.owner_user_id == envelope.user_id:
                conversation.metadata_json = {
                    **dict(conversation.metadata_json or {}),
                    "pending_trip_assignment_message_id": str(pending.id),
                }
        if extraction.departure_date is None and extraction.starts_at is None:
            return f"I read {label}. What date does this flight depart? Reply YYYY-MM-DD."
        trips = await repo.list_trips(envelope.tenant_id, owner_user_id=envelope.user_id)
        candidates = {str(trip.id): trip for trip in trips}
        ordered = [candidates[value] for value in draft["candidate_ids"] if value in candidates]
        user = await repo.get_user(envelope.tenant_id, envelope.user_id)
        if conversation is None:
            conversation = await repo.find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
        home = (
            user.home_airport
            if user and conversation and conversation.metadata_json.get("home_base_confirmed")
            else None
        )
        home_context = (
            f"This returns to your home airport, {home}. "
            if home and extraction.arrival_airport == home
            else ""
        )
        return (
            f"I read {label} on {extraction.departure_date or extraction.starts_at.date()}. "
            + home_context
            + "Is this a separate trip, or part of an existing one?\n"
            + trip_list(ordered)
            + "\nReply “new trip” or “trip 1” (using the list above)."
        )

    async def home_base_prompt(self, envelope: Any, *, source_id: str | None = None) -> str | None:
        async with self._unit_of_work() as uow:
            conversation = await _repo(uow).find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
            if conversation is None or conversation.owner_user_id != envelope.user_id:
                return None
            await uow.session.refresh(conversation, with_for_update=True)
            return _home_base_question(conversation, source_id)

    async def _preference_flow_reply(self, repo, envelope, conversation, metadata, response):
        pending = metadata.get("pending_trip_preference") or metadata.get("recommendation_question")
        if not isinstance(pending, Mapping) or not pending.get("flow_token"):
            return "That preference form expired. Ask for recommendations again to get a fresh one."
        expires_at = _parse_datetime(pending.get("expires_at"))
        if expires_at is None or expires_at <= datetime.now(UTC):
            conversation.metadata_json = {
                **metadata,
                "pending_trip_preference": None,
                "recommendation_question": None,
            }
            return await queue_reply(
                self,
                repo,
                envelope,
                "That preference form expired. Ask for recommendations again to get a fresh one.",
            )
        if response.get("flow_token") != pending["flow_token"]:
            return "That preference form expired or isn't yours. Ask again for a fresh one."
        options = list(pending.get("options") or pending.get("preference_options") or ())
        selected = response.get("preference_option") or response.get("choice")
        if selected is None:
            selected = response.get("option")
        if isinstance(selected, str) and selected.strip().casefold() in {"1", "2"}:
            index = int(selected.strip()) - 1
            selected = options[index] if index < len(options) else None
        if not isinstance(selected, str) or selected.strip().casefold() not in {
            option.casefold() for option in options
        }:
            return "Choose one of the options in the form, then send it again."
        answer = next(
            option for option in options if option.casefold() == selected.strip().casefold()
        )
        key = pending.get("key") or pending.get("preference_key")
        if not isinstance(key, str) or not key:
            return "That preference form is missing its question. Ask again for a fresh one."
        await save_memory(
            repo,
            envelope,
            key,
            answer,
            evidence={"trip_id": pending.get("trip_id"), "question": pending.get("question")},
        )
        trip_interests = dict(metadata.get("trip_interests", {}))
        trip_id = pending.get("trip_id")
        if isinstance(trip_id, str):
            trip_interests[trip_id] = {
                "text": answer,
                "source_message_id": str(envelope.envelope_id),
            }
        conversation.metadata_json = {
            **metadata,
            "pending_trip_preference": None,
            "recommendation_question": None,
            "trip_interests": trip_interests,
        }
        return await queue_reply(
            self,
            repo,
            envelope,
            f"Got it — I'll use that when shaping this trip and future ideas. "
            f"You can change your {key.replace('_', ' ')} anytime.",
        )

    async def _ignore_pending_trip_assignment(self, envelope: Any) -> str | None:
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            pending = await self._pending_trip_message(repo, envelope)
            if pending is None:
                return None
            metadata = dict(pending.metadata_json or {})
            draft = metadata.get("pending_trip_assignment")
            if not isinstance(draft, Mapping):
                return None
            extraction = draft.get("extraction")
            metadata["ignored_trip_assignment"] = {
                "attachment_index": draft.get("attachment_index"),
                "segment_index": draft.get("segment_index"),
                "external_id": (
                    extraction.get("external_id") if isinstance(extraction, Mapping) else None
                ),
            }
            metadata.pop("pending_trip_assignment", None)
            pending.metadata_json = metadata
            work = await check_inbox_claim(uow.session)
            assignment = work.result.get("assignment") if work is not None else None
            if isinstance(assignment, Mapping) and assignment.get("message_id") == str(pending.id):
                work.result = {
                    key: value for key, value in work.result.items() if key != "assignment"
                }
            return await queue_reply(
                self,
                repo,
                envelope,
                "Okay, I'll ignore that flight. It won't be added to a trip.",
            )

    async def _planning_reply_owns_message(self, envelope: Any) -> bool:
        from .plan_conversation import plan_intent

        if plan_intent(envelope.text) in {"create", "recommend", "view", "edit"}:
            return True
        async with self._unit_of_work() as uow:
            conversation = await _repo(uow).find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
            if conversation is None or conversation.owner_user_id != envelope.user_id:
                return False
            metadata = conversation.metadata_json or {}
        return any(
            metadata.get(key)
            for key in (
                "pending_trip_creation",
                "itinerary_question",
                "plan_clarification",
                "pending_trip_preference",
                "recommendation_question",
            )
        )

    async def intake_reply(self, envelope: Any) -> str | None:
        text = envelope.text.strip()
        if re.search(r"\b(?:ignore|skip|discard|dismiss)\b", text, re.I) and re.search(
            r"\b(?:flight|it)\b", text, re.I
        ):
            ignored = await self._ignore_pending_trip_assignment(envelope)
            if ignored is not None:
                return ignored
        async with self._unit_of_work() as uow:
            work = await check_inbox_claim(uow.session)
            assignment = work.result.get("assignment") if work is not None else None
        if assignment is not None and not await self._planning_reply_owns_message(envelope):
            return await self._finish_trip_assignment(envelope, assignment)
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            conversation = await repo.find_conversation_by_thread(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                external_thread_id=envelope.external_thread_id,
            )
            if conversation is None or conversation.owner_user_id != envelope.user_id:
                return None
            metadata = dict(conversation.metadata_json or {})
            clicked = envelope.metadata.get("interactive_reply_id")
            await repo.session.refresh(conversation, with_for_update=True)
            metadata = dict(conversation.metadata_json or {})
            if re.fullmatch(r"(?:hi|hello|hey|start)(?:[ ,]+vayca)?[!. ]*", text, re.I):
                if (
                    self.onboarding_flow_id
                    and envelope.channel is Channel.WHATSAPP
                    and not metadata.get("onboarding_completed")
                ):
                    return (await self._queue_onboarding(repo, envelope, conversation)).text
                if not metadata.get("onboarding_completed") and not _legacy_onboarding_complete(
                    metadata
                ):
                    step = metadata.get("onboarding_step")
                    if step in {"interests", "pace"}:
                        return await queue_reply(
                            self,
                            repo,
                            envelope,
                            _onboarding_question(step),
                            choices=(
                                _ONBOARDING_PACE_CHOICES
                                if step == "pace"
                                else _ONBOARDING_INTEREST_CHOICES
                            ),
                        )
                    return await self._start_text_onboarding(repo, envelope, conversation, metadata)
                prompt = _home_base_question(conversation, envelope.external_message_id)
                if prompt is None:
                    prompt = _reminder_question(conversation, envelope.external_message_id)
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    "Hi, I'm Vayca, your travel assistant. Send your booking photos "
                    "and I'll help organize your trips."
                    + (
                        "\n\n" + prompt
                        if prompt
                        else " Ask me about a flight, your trips, or the weather."
                    ),
                )
            from .vision_boards import handle_command

            if clicked == "vayca:intent:save" or (
                text.casefold().rstrip(".?!") == "save future ideas"
            ):
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    "Send a link, photo, or describe the travel idea you'd like to save for "
                    "later. If you have a destination, include it and I'll put it on the "
                    "right vision board.",
                )

            board_reply = await handle_command(self, repo, envelope, conversation)
            if board_reply is not None:
                return board_reply
            remembered = await memory_reply(repo, envelope, conversation)
            if remembered is not None:
                if (
                    metadata.get("awaiting_home_base")
                    and conversation.metadata_json.get("home_base_confirmed")
                    and re.search(r"\bhome(?: base| airport)?\b", text, re.I)
                ):
                    reminder = _reminder_question(conversation, envelope.external_message_id)
                    if reminder:
                        remembered += f"\n\n{reminder}"
                return await queue_reply(self, repo, envelope, remembered)
            if text.strip().casefold().rstrip(".!?") in {"helpful", "not helpful", "wrong"}:
                previous = (
                    await repo.session.execute(
                        select(AuditLog)
                        .where(
                            AuditLog.tenant_id == envelope.tenant_id,
                            AuditLog.actor_user_id == envelope.user_id,
                            AuditLog.event_type == "agent.delivery",
                        )
                        .order_by(AuditLog.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                helpful = text.strip().casefold().rstrip(".!?") == "helpful"
                await repo.create_audit_log(
                    envelope.tenant_id,
                    actor_user_id=envelope.user_id,
                    event_type="agent.feedback",
                    entity_type="message",
                    entity_id=envelope.envelope_id,
                    details={
                        "status": "helpful" if helpful else "not_helpful",
                        "source_message_id": str(previous.entity_id) if previous else None,
                    },
                )
                run_id = _optional_uuid(envelope.metadata.get("agent_run_id"))
                if run_id is None:
                    latest_run = await repo.session.scalar(
                        select(AgentRun)
                        .where(
                            AgentRun.tenant_id == envelope.tenant_id,
                            AgentRun.user_id == envelope.user_id,
                            AgentRun.created_at > datetime.now(UTC) - timedelta(hours=24),
                        )
                        .order_by(AgentRun.created_at.desc())
                        .limit(1)
                    )
                    run_id = latest_run.id if latest_run is not None else None
                if run_id is not None:
                    repo.session.add(
                        UserFeedback(
                            tenant_id=envelope.tenant_id,
                            run_id=run_id,
                            user_id=envelope.user_id,
                            feedback_type="explicit_rating",
                            dimension="overall",
                            sentiment="positive" if helpful else "negative",
                            text=text,
                            payload={
                                "source_message_id": str(previous.entity_id) if previous else None
                            },
                            data_provenance={"source": "user_message"},
                        )
                    )
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    "Thanks, I've recorded your feedback."
                    + ("" if helpful else " What should I correct?"),
                )
            if isinstance(clicked, str) and clicked.startswith("vayca:trip:"):
                try:
                    trip_id = UUID(clicked.removeprefix("vayca:trip:"))
                except ValueError:
                    return "That trip option is invalid. Ask “show my trips” for fresh options."
                trip = await repo.get_trip(envelope.tenant_id, trip_id)
                if trip is None or trip.owner_user_id != envelope.user_id:
                    return (
                        "That trip isn't available to you. Ask “show my trips” for fresh options."
                    )
                await _select_query_trip(repo, conversation, trip_id)
                return None
            if text.casefold() in {"stop", "stop reminders", "unsubscribe"}:
                metadata.update(reminders_opt_in=False, reminder_delivery_enabled=False)
                conversation.metadata_json = metadata
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    "Trip reminders are off. You can still ask me about your trips.",
                )
            if text.casefold().rstrip(".!?") in {
                "start reminders",
                "enable reminders",
                "resume reminders",
            }:
                metadata.update(
                    reminders_opt_in=True,
                    reminder_delivery_enabled=True,
                    reminder_consent_message_id=str(envelope.external_message_id),
                    reminder_consent_at=envelope.timestamp.isoformat(),
                )
                conversation.metadata_json = metadata
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    "Trip updates are on. I'll alert you about material flight changes.",
                )
            if metadata.get("awaiting_reminder_preference"):
                answer = text.casefold().strip().rstrip(".!?")
                if answer in {"yes", "y", "yeah", "yep", "sure", "please", "yes please"}:
                    metadata.update(
                        reminders_opt_in=True,
                        reminder_delivery_enabled=True,
                        awaiting_reminder_preference=False,
                        reminder_consent_message_id=str(envelope.external_message_id),
                        reminder_consent_at=envelope.timestamp.isoformat(),
                    )
                    conversation.metadata_json = metadata
                    return await queue_reply(
                        self,
                        repo,
                        envelope,
                        "Got it. I'll remind you about material flight changes "
                        "and check-in timing.",
                    )
                if answer in {"no", "n", "no thanks", "not now", "don't remind me"}:
                    metadata.update(
                        reminders_opt_in=False,
                        reminder_delivery_enabled=False,
                        awaiting_reminder_preference=False,
                        reminder_consent_message_id=str(envelope.external_message_id),
                        reminder_consent_at=envelope.timestamp.isoformat(),
                    )
                    conversation.metadata_json = metadata
                    return await queue_reply(
                        self,
                        repo,
                        envelope,
                        "Okay, I won't send flight reminders. You can change this anytime.",
                    )
            onboarding_reply = await self._text_onboarding_reply(
                repo, envelope, conversation, metadata
            )
            if onboarding_reply is not None:
                return onboarding_reply
            if "flow_response" in envelope.metadata:
                response = envelope.metadata["flow_response"]
                if isinstance(response, Mapping) and response.get("form") == "vayca_preference_v1":
                    return await self._preference_flow_reply(
                        repo, envelope, conversation, metadata, response
                    )
                if (
                    not isinstance(response, Mapping)
                    or response.get("form") != "vayca_onboarding_v1"
                    or not metadata.get("onboarding_flow_token")
                    or response.get("flow_token") != metadata["onboarding_flow_token"]
                    or (
                        _parse_datetime(metadata.get("onboarding_flow_expires_at"))
                        or datetime.min.replace(tzinfo=UTC)
                    )
                    < datetime.now(UTC)
                ):
                    return "That form expired or isn't yours. Send “Hi Vayca” to start again."
                raw_interests = response.get("travel_interests", "")
                travel_interests = (
                    " ".join(raw_interests.split()) if isinstance(raw_interests, str) else None
                )
                raw_food = response.get("food_preferences", "")
                food_preferences = " ".join(raw_food.split()) if isinstance(raw_food, str) else None
                if raw_food is None:
                    food_preferences = ""
                raw_pace = response.get("travel_pace", "")
                travel_pace = (
                    " ".join(raw_pace.split()).casefold() if isinstance(raw_pace, str) else None
                )
                if (
                    travel_interests is None
                    or food_preferences is None
                    or travel_pace is None
                    or not travel_interests
                    or not travel_pace
                    or len(travel_interests) > 500
                    or len(food_preferences) > 500
                    or travel_pace not in {"", "relaxed", "balanced", "packed"}
                ):
                    return "Reopen setup and use short text answers plus a valid travel pace."
                raw_airport = response.get("home_airport", "")
                airport = (
                    home_airport(raw_airport.strip().upper())
                    if isinstance(raw_airport, str) and raw_airport.strip()
                    else None
                )
                if (raw_airport and airport is None) or response.get("reminders") not in (
                    "yes",
                    "no",
                ):
                    return (
                        "Reopen setup, use a valid airport code, and choose a reminder preference."
                    )
                if airport:
                    user = await repo.get_user(envelope.tenant_id, envelope.user_id)
                    user.home_airport = airport
                    await save_memory(repo, envelope, "home_airport", airport)
                    metadata.update(
                        home_base_confirmed=True, home_base_asked=True, awaiting_home_base=False
                    )
                if travel_interests:
                    await save_memory(repo, envelope, "travel_interests", travel_interests)
                if food_preferences:
                    await save_memory(repo, envelope, "food_preferences", food_preferences)
                if travel_pace:
                    await save_memory(repo, envelope, "travel_pace", travel_pace)
                metadata.update(
                    reminders_opt_in=response["reminders"] == "yes",
                    reminder_delivery_enabled=response["reminders"] == "yes",
                    awaiting_reminder_preference=False,
                    reminder_consent_message_id=str(envelope.external_message_id),
                    reminder_consent_at=envelope.timestamp.isoformat(),
                    onboarding_completed=True,
                )
                metadata.pop("onboarding_step", None)
                metadata.pop("onboarding_flow_token", None)
                metadata.pop("onboarding_flow_expires_at", None)
                conversation.metadata_json = metadata
                reply = (
                    "Preferences saved. You're all set. I can recommend places, plan a trip, "
                    "save ideas for future trips, and organize booking photos into your itinerary."
                    + (f" Your home airport is {airport}." if airport else "")
                    + (
                        " Reminders are on; I'll alert you about material flight changes."
                        if metadata["reminders_opt_in"]
                        else " Reminders are off."
                    )
                )
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    reply,
                    choices=_onboarding_action_choices(),
                )
            if re.search(r"\bhome(?: base| airport)?\b", text, re.I) or (
                metadata.get("awaiting_home_base")
                and not metadata.get("recommendation_question")
                and re.fullmatch(r"[A-Za-z]{3}", text)
            ):
                airport = home_airport(text)
                if airport is None:
                    return "Which airport do you use as home? Please send its three-letter code."
                user = await repo.get_user(envelope.tenant_id, envelope.user_id)
                user.home_airport = airport
                metadata.update(
                    home_base_asked=True, awaiting_home_base=False, home_base_confirmed=True
                )
                conversation.metadata_json = metadata
                reminder = _reminder_question(conversation, envelope.external_message_id)
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    f"Saved {airport} as your home airport. "
                    "I'll use it as context and ask before grouping an uncertain flight."
                    + (f"\n\n{reminder}" if reminder else ""),
                )
            # Photo assignment must not consume another feature's interactive buttons.
            if clicked and not str(clicked).startswith(("vayca:new:", "vayca:join:")):
                return None
            confirmation = re.fullmatch(
                r"(?:confirm(?:ed)?|correct|looks right|that(?:'s| is) right)[!. ]*",
                text,
                re.I,
            )
            if not clicked and confirmation:
                pending = await self._pending_trip_message(repo, envelope)
                if pending is None:
                    return await queue_reply(
                        self,
                        repo,
                        envelope,
                        "I don't have an unassigned flight waiting for confirmation. "
                        "Send the flight screenshot again if it still needs review.",
                    )
                question = await self._pending_trip_question(repo, envelope)
                return await queue_reply(
                    self,
                    repo,
                    envelope,
                    "Got it — those flight details look right. I won't mix them into another "
                    "trip.\n\n" + (question or "Which trip should I attach them to?"),
                )
            if not is_flight_assignment_reply(text, clicked):
                return None
            pending = await self._pending_trip_message(repo, envelope)
            if pending is None:
                if clicked:
                    return "That photo choice has already been handled. Ask “show my trips”."
                return None
            draft = pending.metadata_json["pending_trip_assignment"]
            separate = bool(re.search(r"\b(new|separate)\s+trip\b", text, re.I))
            number = trip_number(text) if re.fullmatch(r"trip\s*#?\s*\d+", text, re.I) else None
            extraction = ReservationExtraction.model_validate(draft["extraction"])
            selected = None
            if clicked:
                if clicked == f"vayca:new:{pending.id}":
                    separate = True
                elif isinstance(clicked, str) and clicked.startswith(f"vayca:join:{pending.id}:"):
                    target = clicked.rsplit(":", 1)[-1]
                    if target not in draft["candidate_ids"]:
                        return "That trip option is no longer available. Ask “show my trips”."
                    selected = UUID(target)
                else:
                    return "That option belongs to an older photo. Please use the latest choices."
            elif number is not None:
                ids = draft["candidate_ids"]
                if not 1 <= number <= len(ids):
                    return (
                        "Please choose one of the trip numbers in my question, or say “new trip”."
                    )
                selected = UUID(ids[number - 1])
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                try:
                    day = date.fromisoformat(text)
                except ValueError:
                    return "That date isn't valid. Please use YYYY-MM-DD."
                extraction = extraction.model_copy(
                    update={
                        "departure_date": day,
                        "starts_at": local_airport_datetime_for_clock(
                            day, extraction.departure_time_local, extraction.departure_airport
                        )
                        if extraction.departure_time_local
                        else None,
                    }
                )
            elif not separate:
                return None
            assignment = {
                "message_id": str(pending.id),
                "attachment_index": draft["attachment_index"],
                "segment_index": draft["segment_index"],
                "extraction": extraction.model_dump(mode="json"),
                "selected_trip_id": str(selected) if selected else None,
                "separate_trip": separate,
            }
            work = await check_inbox_claim(uow.session)
            if work is not None:
                work.result = {**work.result, "assignment": assignment}
        return await self._finish_trip_assignment(envelope, assignment)

    async def _finish_trip_assignment(self, envelope, assignment):
        result = assignment.get("result")
        if result is None:
            async with self._unit_of_work() as uow:
                pending = await uow.session.scalar(
                    select(Message).where(
                        Message.tenant_id == envelope.tenant_id,
                        Message.sender_user_id == envelope.user_id,
                        Message.id == UUID(assignment["message_id"]),
                    )
                )
                if pending is None:
                    raise NotFoundError("assignment photo is not available to this owner")
                source = IncomingEnvelope(
                    tenant_id=pending.tenant_id,
                    user_id=pending.sender_user_id,
                    channel=pending.channel,
                    provider=pending.provider,
                    external_message_id=pending.external_message_id,
                    external_thread_id=pending.external_thread_id,
                    sender=pending.sender,
                    text=pending.text,
                    timestamp=pending.occurred_at,
                    metadata=pending.metadata_json,
                )
                attachment = MessageAttachment.model_validate(
                    pending.attachments[assignment["attachment_index"]]
                )
            result = await self.record_attachment_extraction(
                source,
                pending.id,
                assignment["attachment_index"],
                attachment,
                ReservationExtraction.model_validate(assignment["extraction"]),
                segment_index=assignment["segment_index"],
                selected_trip_id=UUID(assignment["selected_trip_id"])
                if assignment["selected_trip_id"]
                else None,
                separate_trip=assignment["separate_trip"],
            )
        question = await self.pending_trip_question(envelope)
        if result.get("trip_id"):
            prompt = (
                await self.home_base_prompt(envelope, source_id=envelope.external_message_id)
                if not question
                else None
            )
            return (
                "Saved that flight to "
                + ("a separate trip." if assignment["separate_trip"] else "the selected trip.")
                + (
                    "\n\n" + (question or prompt)
                    if question or prompt
                    else " Ask “show my trips” to see the list."
                )
            )
        return question

    async def get_query_trip(self, envelope: Any) -> dict[str, object] | str | None:
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            from .social import list_shared_trips, trip_access

            shared_rows = await list_shared_trips(repo, envelope.tenant_id, envelope.user_id)
            if re.search(
                r"\b(?:my trips|what trips|list trips|show trips|do you remember)\b",
                envelope.text,
                re.I,
            ):
                trips = await repo.list_trips(envelope.tenant_id, owner_user_id=envelope.user_id)
                if not trips:
                    return None
                pending = await self.pending_trip_question(envelope, repo=repo)
                return (
                    "Your trips (by travel date):\n"
                    + trip_list(trips)
                    + (
                        "\n\nOne saved photo still needs your decision:\n" + pending
                        if pending
                        else ""
                    )
                )
            number = trip_number(envelope.text)
            metadata = envelope.metadata if isinstance(envelope.metadata, Mapping) else {}
            conversation = await repo.find_conversation_for_message(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                conversation_id=_maybe_uuid(metadata.get("conversation_id")),
                external_thread_id=envelope.external_thread_id,
                reply_to_id=(str(metadata["reply_to_id"]) if metadata.get("reply_to_id") else None),
            )
            if conversation is None or conversation.owner_user_id != envelope.user_id:
                raise TenantScopeError("conversation is not owned by sender")
            conversations = await repo.list_conversations(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
            )
            work = await check_inbox_claim(repo.session)
            selection = work.result.get("trip_selection") if work is not None else None
            if selection:
                if selection["conversation_id"] != str(conversation.id):
                    raise TenantScopeError("trip selection belongs to another conversation")
                chosen = await repo.get_trip(envelope.tenant_id, UUID(selection["trip_id"]))
                if chosen is None:
                    raise TenantScopeError("selected trip is no longer owned by sender")
                await trip_access(repo, envelope.tenant_id, envelope.user_id, chosen.id)
            elif number is not None:
                trips = await repo.list_trips(envelope.tenant_id, owner_user_id=envelope.user_id)
                if not 1 <= number <= len(trips):
                    return "Which trip did you mean?\n" + trip_list(trips)
                chosen = trips[number - 1]
                await _select_query_trip(repo, conversation, chosen.id)
            else:
                clues = trip_query_clues(envelope.text)
                if clues:
                    matches = await repo.find_trips_by_clues(
                        envelope.tenant_id, envelope.user_id, clues
                    )
                    if not matches:
                        matches = [
                            trip
                            for shared in shared_rows
                            if (trip := await repo.get_trip(envelope.tenant_id, shared["trip_id"]))
                            and any(
                                str(value).casefold()
                                in f"{trip.name} {trip.destination or ''}".casefold()
                                for _, values in clues
                                for value in values
                            )
                        ]
                    if len(matches) != 1:
                        trips = await repo.list_trips(
                            envelope.tenant_id, owner_user_id=envelope.user_id
                        )
                        if not trips:
                            trips = [
                                trip
                                for shared in shared_rows
                                if (
                                    trip := await repo.get_trip(
                                        envelope.tenant_id, shared["trip_id"]
                                    )
                                )
                            ]
                        if not trips:
                            return None
                        return (
                            "I couldn't identify just one trip from those details. Which trip?\n"
                            + trip_list(trips)
                        )
                    chosen = matches[0]
                    await _select_query_trip(repo, conversation, chosen.id)
                else:
                    chosen = None
                    for candidate in conversations:
                        active = (candidate.metadata_json or {}).get("active_trip_id")
                        if not active:
                            continue
                        try:
                            candidate_trip = await repo.get_trip(
                                envelope.tenant_id, UUID(str(active))
                            )
                        except (TypeError, ValueError):
                            candidate_trip = None
                        if candidate_trip is None:
                            continue
                        try:
                            await trip_access(
                                repo, envelope.tenant_id, envelope.user_id, candidate_trip.id
                            )
                        except TenantScopeError:
                            continue
                        chosen = candidate_trip
                        if candidate.id != conversation.id:
                            await _select_query_trip(repo, conversation, chosen.id)
                        break
                if chosen is None:
                    trips = await repo.list_trips(
                        envelope.tenant_id, owner_user_id=envelope.user_id, limit=2
                    )
                    if not trips:
                        trips = [
                            trip
                            for shared in shared_rows[:2]
                            if (trip := await repo.get_trip(envelope.tenant_id, shared["trip_id"]))
                        ]
                    if not trips:
                        return None
                    if len(trips) > 1:
                        trips = await repo.list_trips(
                            envelope.tenant_id, owner_user_id=envelope.user_id
                        )
                        if not trips:
                            trips = [
                                trip
                                for shared in shared_rows
                                if (
                                    trip := await repo.get_trip(
                                        envelope.tenant_id, shared["trip_id"]
                                    )
                                )
                            ]
                        return (
                            "Which trip do you mean?\n"
                            + trip_list(trips)
                            + "\nReply “trip 1”, for example."
                        )
                    chosen = trips[0]
            items = await repo.list_trip_items(envelope.tenant_id, chosen.id)
            travelers = await repo.list_trip_travelers(envelope.tenant_id, chosen.id)
            trip_projection = _trip_projection(chosen)
            items_projection = [_item_projection(row) for row in items]
            travelers_projection = [_traveler_projection(row) for row in travelers]
            if chosen.owner_user_id != envelope.user_id:
                _redact_shared_projection(
                    trip_projection,
                    items_projection,
                    travelers_projection,
                )
            return {
                "trip": trip_projection,
                "items": items_projection,
                "travelers": travelers_projection,
            }

    async def get_weather(
        self,
        location: str,
        *,
        date: date | str | None = None,
        days: int = 1,
    ) -> Any:
        """Stable agent-tool seam for current or forecast weather."""

        assert self.weather_service is not None
        return await self.weather_service.get_weather(location, date=date, days=days)

    async def booking_evidence_reply(self, envelope, trip_id, query):
        async with self._unit_of_work() as uow:
            rows = await _repo(uow).search_booking_evidence(
                envelope.tenant_id,
                envelope.user_id,
                UUID(str(trip_id)),
                query,
            )
        await self.record_telemetry(
            envelope,
            "retrieval",
            trip_id=str(trip_id),
            evidence_count=len(rows),
            source_ids=[str(row["message_id"]) for row in rows],
        )
        if not rows:
            return (
                "I couldn't find evidence for that in this trip's saved booking photos. "
                "I can't confirm it from the documents I have. Send the relevant booking terms."
            )
        return (
            "Your saved booking evidence:\n\n"
            + "\n\n".join(
                f"Photo {str(row['message_id'])[:8]} · received {row['occurred_at']:%b %d, %Y}\n"
                + str(row["excerpt"])[:600]
                for row in rows
            )
            + "\n\nThese are document excerpts, not a live airline-policy check."
        )

    async def get_flight_status(
        self,
        airline_code: str,
        flight_number: str,
        departure_date: date | str,
    ) -> FlightObservation | None:
        """Stable agent-tool seam for one dated flight lookup."""

        assert self.flight_service is not None
        return await self.flight_service.get_flight_status(
            airline_code, flight_number, departure_date
        )

    async def get_flight_status_by_identifier(
        self,
        flight: str,
        *,
        departure_date: date | str,
    ) -> FlightObservation | None:
        """Convenience tool seam for identifiers such as ``DL435``."""

        assert self.flight_service is not None
        return await self.flight_service.get_flight_status_by_identifier(
            flight, departure_date=departure_date
        )

    async def approval_thread(
        self,
        tenant_id: UUID,
        user_id: UUID,
        approval_id: UUID,
        *,
        require_pending: bool = True,
    ) -> str:
        """Validate a pending approval and return its persisted graph thread."""

        request = GraphRequest(
            request_id=f"approval:{approval_id}",
            tenant_id=str(tenant_id),
            user_id=str(user_id),
        )
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            approval = await repo.get_approval(tenant_id, approval_id)
            if approval is None:
                raise NotFoundError(f"approval {approval_id} is not in tenant scope")
            trip = await repo.get_trip(tenant_id, approval.trip_id)
            if trip is None:
                raise NotFoundError(f"trip {approval.trip_id} is not in tenant scope")
            request = GraphRequest(
                request_id=request.request_id,
                tenant_id=request.tenant_id,
                user_id=request.user_id,
                trip_id=str(trip.id),
            )
            await self._assert_user_access(repo, request, trip)
            status = getattr(approval.status, "value", approval.status)
            if require_pending and str(status) != ApprovalStatus.PENDING.value:
                raise ApprovalAlreadyResolvedError(f"approval {approval_id} is already {status}")
            thread_id = str(getattr(approval, "graph_thread_id", "") or "").strip()
            thread_id = thread_id or self._approval_threads.get((tenant_id, approval_id), "")
            if not thread_id:
                result = await _session(uow).execute(
                    select(AuditLog)
                    .where(
                        AuditLog.tenant_id == tenant_id,
                        AuditLog.entity_type == "approval",
                        AuditLog.entity_id == approval_id,
                    )
                    .order_by(AuditLog.created_at.desc())
                )
                for audit in result.scalars():
                    details = audit.details if isinstance(audit.details, Mapping) else {}
                    candidate = str(details.get("graph_thread_id") or "").strip()
                    if candidate:
                        thread_id = candidate
                        break
            if not thread_id:
                raise NotFoundError(f"approval {approval_id} has no graph thread")
            expected_prefix = f"v2:{tenant_id}:{approval.requested_by_user_id or 'system'}:"
            if approval.requested_by_user_id != user_id or trip.owner_user_id != user_id:
                raise TenantScopeError("approval must be answered by its requesting owner")
            if not thread_id.startswith(expected_prefix):
                raise TenantScopeError(
                    "legacy or mismatched approval checkpoint; request a new approval"
                )
            self._approval_threads[(tenant_id, approval_id)] = thread_id
            return thread_id

    async def _impact(self, request: GraphRequest) -> ImpactAnalysis:
        tenant_id = _uuid(request.tenant_id, "tenant_id")
        trip_id = _request_trip_id(request, required=True)
        assert trip_id is not None
        async with self._unit_of_work() as uow:
            repo = _repo(uow)
            trip = await repo.get_trip(tenant_id, trip_id)
            if trip is None:
                raise NotFoundError(f"trip {trip_id} is not in tenant scope")
            await self._assert_user_access(repo, request, trip)
            items = await repo.list_trip_items(tenant_id, trip_id)
            dependencies = await repo.list_trip_dependencies(tenant_id, trip_id)
            changed_id = _resolve_changed_item(request.payload, items)
            if changed_id is None:
                raise ValueError("changed_item_id or flight_number is required for impact analysis")
            changed = next(item for item in items if item.id == changed_id)
            return self.impact_service.analyze(
                changed,
                items,
                dependencies,
                _payload_delay(request.payload),
                observed_arrival_at=_payload_datetime(
                    request.payload, "actual_arrival_at", "observed_arrival_at", "arrival_at"
                ),
            )

    async def _assert_trip_access(
        self, repo: Repository, request: GraphRequest, trip_id: UUID
    ) -> None:
        trip = await repo.get_trip(_uuid(request.tenant_id, "tenant_id"), trip_id)
        if trip is None:
            raise NotFoundError(f"trip {trip_id} is not in tenant scope")
        await self._assert_user_access(repo, request, trip)

    async def _assert_user_access(self, repo: Repository, request: GraphRequest, trip: Any) -> None:
        user_id = _request_user_id(request)
        if user_id is None:
            return
        if await repo.get_user(_uuid(request.tenant_id, "tenant_id"), user_id) is None:
            raise TenantScopeError(f"user {user_id} is not in tenant scope")
        from .social import trip_access

        await trip_access(repo, _uuid(request.tenant_id, "tenant_id"), user_id, trip.id)

    async def _apply_simulated_update(
        self, repo: Repository, action: Any, execution_id: UUID
    ) -> None:
        if action.target_item_id is None:
            return
        item = await repo.get_trip_item(action.tenant_id, action.target_item_id)
        if item is None:
            raise NotFoundError(f"target item {action.target_item_id} is not in tenant scope")
        params = action.parameters if isinstance(action.parameters, Mapping) else {}
        metadata = dict(item.metadata_json or {})
        extra_metadata = params.get("metadata")
        if isinstance(extra_metadata, Mapping):
            metadata.update(_json_safe(extra_metadata))
        metadata.update(
            {
                "last_simulated_action": str(action.id),
                "last_simulated_execution": str(execution_id),
                "impact_status": "resolved",
            }
        )
        item.metadata_json = metadata
        for field_name, parameter_name in (
            ("title", "new_title"),
            ("location", "new_location"),
            ("confirmation_code", "new_confirmation_code"),
        ):
            value = params.get(parameter_name)
            if isinstance(value, str) and value.strip():
                setattr(item, field_name, value)
        for field_name, parameter_name in (
            ("starts_at", "new_starts_at"),
            ("ends_at", "new_ends_at"),
        ):
            value = _parse_datetime(params.get(parameter_name))
            if value is not None:
                setattr(item, field_name, value)
        item.updated_at = datetime.now(UTC)

    async def _send_response(
        self,
        state: Mapping[str, object],
        text: str,
        *,
        choices: list[dict[str, str]] | None = None,
        cta: dict[str, str] | None = None,
    ) -> str:
        request_key = str(state.get("request_id") or "")
        if not request_key:
            return "not_sent"
        payload = state.get("payload")
        values = payload if isinstance(payload, Mapping) else {}
        recipient = values.get("recipient") or values.get("sender")
        if not recipient:
            return "not_sent"
        adapter_name = str(values.get("channel_adapter") or values.get("provider") or "console")
        assert self.channel_registry is not None
        if adapter_name != "private-api" and self.channel_registry.get(adapter_name) is None:
            adapter_name = (
                "console" if self.channel_registry.get("console") is not None else adapter_name
            )
        if adapter_name != "private-api" and self.channel_registry.get(adapter_name) is None:
            return "not_sent"
        raw_channel = str(values.get("channel") or "test")
        try:
            channel = Channel(raw_channel)
        except ValueError:
            channel = Channel.TEST
        message = OutboundMessage(
            tenant_id=_uuid(state.get("tenant_id"), "tenant_id"),
            channel=channel,
            recipient=str(recipient),
            text=text,
            thread_id=str(values.get("thread_id")) if values.get("thread_id") else None,
            reply_to_id=str(values.get("reply_to_id")) if values.get("reply_to_id") else None,
            metadata={
                "idempotency_key": f"response:{request_key}",
                **({"agent_run_id": values["agent_run_id"]} if values.get("agent_run_id") else {}),
                **(
                    {"error_code": state["error_code"]}
                    if isinstance(state.get("error_code"), str)
                    and re.fullmatch(r"[a-z_]{1,100}", state["error_code"])
                    else {}
                ),
                **({"whatsapp_choices": choices} if choices else {}),
                **({"whatsapp_cta": cta} if cta else {}),
            },
        )
        return await self.send_outbound(
            adapter_name,
            message,
            key=f"response:{request_key}",
            user_id=_maybe_uuid(state.get("user_id")),
        )

    async def send_outbound(self, provider, message, *, key, user_id=None) -> str:
        from .outbox import dispatch, enqueue

        async with self._unit_of_work() as uow:
            delivery, _ = await enqueue(uow.repo, provider, message, key=key, user_id=user_id)
            provider = delivery.provider
        outcome = await dispatch(
            self.session_factory, self.channel_registry, message.tenant_id, delivery.id
        )
        if outcome in {"accepted", "delivered", "read"}:
            if provider == "private-api":
                return "private_available"
            return "console_accepted" if provider == "console" else "provider_accepted"
        return {"failed": "provider_rejected", "pending": "queued", "retry": "queued"}.get(
            outcome, outcome
        )

    def _unit_of_work(self) -> UnitOfWork:
        """Use the API-provided UoW factory when one is available."""

        uow = (
            self.unit_of_work_factory()
            if self.unit_of_work_factory
            else UnitOfWork(self.session_factory)
        )
        uow.enforce_inbox = True
        return uow


async def _select_query_trip(repo, conversation, trip_id):
    work = await check_inbox_claim(repo.session)
    if work is None:
        conversation.metadata_json = {**conversation.metadata_json, "active_trip_id": str(trip_id)}
        return
    if conversation.tenant_id != work.tenant_id or conversation.owner_user_id != work.user_id:
        raise TenantScopeError("trip selection is outside the active inbox owner scope")
    work.result = {
        **work.result,
        "trip_selection": {
            "conversation_id": str(conversation.id),
            "trip_id": str(trip_id),
            "previous_trip_id": conversation.metadata_json.get("active_trip_id"),
        },
    }


def _home_base_question(conversation, source_id=None):
    metadata = dict(conversation.metadata_json or {})
    if metadata.get("home_base_asked") and (
        source_id is None
        or metadata.get("home_base_prompt_source") != source_id
        or not metadata.get("awaiting_home_base")
    ):
        return None
    metadata.update(home_base_asked=True, awaiting_home_base=True)
    if source_id is not None:
        metadata["home_base_prompt_source"] = source_id
    conversation.metadata_json = metadata
    return (
        "What's your home airport? Reply with its code, for example “home SFO”. "
        "I'll remember it for your trips."
    )


def _reminder_question(conversation, source_id=None):
    metadata = dict(conversation.metadata_json or {})
    if metadata.get("reminders_opt_in") in (True, False):
        return None
    if source_id is not None and metadata.get("reminder_prompt_source") == source_id:
        return None
    metadata["awaiting_reminder_preference"] = True
    if source_id is not None:
        metadata["reminder_prompt_source"] = source_id
    conversation.metadata_json = metadata
    return "Do you want me to remind you about flight changes and check-in timing? Reply yes or no."


def _repo(uow: UnitOfWork) -> Repository:
    if uow.repository is None:
        raise RuntimeError("unit of work has not been entered")
    return uow.repository


def _session(uow: UnitOfWork) -> Any:
    if uow.session is None:
        raise RuntimeError("unit of work has not been entered")
    return uow.session


def _action_contract(row: Any) -> ProposedActionContract:
    return ProposedActionContract(
        id=row.id,
        tenant_id=row.tenant_id,
        trip_id=row.trip_id,
        action_type=row.action_type,
        target_item_id=row.target_item_id,
        title=row.title,
        description=row.description,
        rationale=row.rationale,
        parameters=dict(row.parameters or {}),
        requires_approval=row.requires_approval,
        idempotency_key=row.idempotency_key,
    )


def _action_view(row: Any) -> ActionView:
    return ActionView(
        action_id=str(row.id),
        action_type=str(getattr(row.action_type, "value", row.action_type)),
        target_item_id=str(row.target_item_id) if row.target_item_id else None,
        title=row.title,
        description=row.description,
        requires_approval=bool(row.requires_approval),
        idempotency_key=row.idempotency_key,
    )


def _trip_projection(row: Any) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "owner_user_id": str(row.owner_user_id),
        "name": row.name,
        "destination": row.destination,
        "starts_on": _projection_value(row.starts_on),
        "ends_on": _projection_value(row.ends_on),
        "timezone": row.timezone,
        "status": _projection_value(row.status),
    }


def _item_projection(row: Any) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "trip_id": str(row.trip_id),
        "kind": _projection_value(row.kind),
        "title": row.title,
        "starts_at": _projection_value(row.starts_at),
        "ends_at": _projection_value(row.ends_at),
        "timezone": row.timezone,
        "location": row.location,
        "provider": row.provider,
        "external_id": row.external_id,
        "confirmation_code": row.confirmation_code,
        "metadata": _projection_value(row.metadata_json),
    }


def _redact_shared_projection(
    trip_projection: dict[str, object],
    items_projection: list[dict[str, object]],
    travelers_projection: list[dict[str, object]],
) -> None:
    trip_projection["owner_user_id"] = None
    safe_metadata = {
        "plan_status",
        "plan_managed",
        "plan_note",
        "departure_airport",
        "arrival_airport",
    }
    for item in items_projection:
        item["external_id"] = None
        item["confirmation_code"] = None
        if item.get("kind") == TripItemKind.FLIGHT.value:
            item["title"] = "flight"
        item["metadata"] = {
            key: value for key, value in (item["metadata"] or {}).items() if key in safe_metadata
        }
    for traveler in travelers_projection:
        traveler["metadata"] = {}


def _traveler_projection(row: TripTraveler) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "trip_id": str(row.trip_id),
        "display_name": row.display_name,
        "metadata": _projection_value(row.metadata_json),
    }


def _traveler_assignment_projection(row: TripItemTraveler) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "trip_id": str(row.trip_id),
        "trip_item_id": str(row.trip_item_id),
        "traveler_id": str(row.traveler_id),
        "role": row.role,
        "metadata": _projection_value(row.metadata_json),
    }


def _dependency_projection(row: Any) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "trip_id": str(row.trip_id),
        "source_item_id": str(row.source_item_id),
        "target_item_id": str(row.target_item_id),
        "relationship": _projection_value(row.relationship),
        "buffer_minutes": row.buffer_minutes,
    }


def _action_projection(row: Any) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "trip_id": str(row.trip_id),
        "action_type": _projection_value(row.action_type),
        "target_item_id": str(row.target_item_id) if row.target_item_id else None,
        "triggering_event_id": (
            str(row.triggering_event_id) if getattr(row, "triggering_event_id", None) else None
        ),
        "title": row.title,
        "description": row.description,
        "rationale": row.rationale,
        "parameters": _projection_value(row.parameters),
        "requires_approval": bool(row.requires_approval),
        "idempotency_key": row.idempotency_key,
        "estimated_cost": _projection_value(getattr(row, "estimated_cost", None)),
        "currency": getattr(row, "currency", None),
        "reversible": bool(getattr(row, "reversible", False)),
        "status": _projection_value(getattr(row, "status", "proposed")),
    }


def _approval_projection(row: Any) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "trip_id": str(row.trip_id),
        "proposed_action_id": str(row.proposed_action_id),
        "graph_thread_id": getattr(row, "graph_thread_id", ""),
        "requested_by_user_id": (
            str(row.requested_by_user_id) if row.requested_by_user_id else None
        ),
        "status": _projection_value(row.status),
        "response": row.response,
        "responded_by_user_id": (
            str(row.responded_by_user_id) if row.responded_by_user_id else None
        ),
        "requested_at": _projection_value(row.requested_at),
        "responded_at": _projection_value(row.responded_at),
    }


def _execution_projection(row: Any) -> dict[str, object]:
    return {
        "id": str(row.id),
        "tenant_id": str(row.tenant_id),
        "proposed_action_id": str(row.proposed_action_id),
        "idempotency_key": row.idempotency_key,
        "status": _projection_value(row.status),
        "started_at": _projection_value(row.started_at),
        "completed_at": _projection_value(row.completed_at),
        "external_reference": row.external_reference,
        "result": _projection_value(row.result),
        "error": row.error,
    }


def _projection_value(value: Any) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _projection_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_projection_value(item) for item in value]
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, (str, int, float, bool)):
        return enum_value
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return isoformat()
    return str(value)


def _same_flight_item(
    candidate: Any,
    extraction: ReservationExtraction,
    *,
    date_was_inferred: bool = False,
) -> bool:
    identifier = (extraction.external_id or "").casefold()
    if not identifier or getattr(candidate, "kind", None) is not TripItemKind.FLIGHT:
        return False
    values = {
        str(value).casefold()
        for value in (getattr(candidate, "external_id", None), getattr(candidate, "title", None))
        if value
    }
    if identifier not in values:
        return False
    metadata = getattr(candidate, "metadata_json", {}) or {}
    if not isinstance(metadata, Mapping):
        return False
    for field_name in ("departure_airport", "arrival_airport"):
        old, new = metadata.get(field_name), getattr(extraction, field_name)
        if old and new and str(old).upper() != new:
            return False
    travel_date = extraction.departure_date or (
        local_airport_date(extraction.starts_at, extraction.departure_airport)
        if extraction.starts_at is not None
        else None
    )
    candidate_date = (
        local_airport_date(candidate.starts_at, metadata.get("departure_airport"))
        if getattr(candidate, "starts_at", None) is not None
        else None
    )
    if candidate_date is None and metadata.get("departure_date"):
        try:
            candidate_date = date.fromisoformat(str(metadata["departure_date"]))
        except ValueError:
            return False
    if travel_date is not None and candidate_date == travel_date:
        return True
    if not (metadata.get("date_inferred") or date_was_inferred):
        return False
    # A date inferred from a neighboring leg is weaker evidence than the
    # booking's explicit date. Departure time is the stable schedule key;
    # arrival OCR can differ when a document crosses time zones.
    departure_time = metadata.get("departure_time_local")
    return bool(
        departure_time
        and extraction.departure_time_local
        and str(departure_time).casefold() == extraction.departure_time_local.casefold()
    )


def _infer_continuation_flight(
    extraction: ReservationExtraction, items: Sequence[Any]
) -> tuple[ReservationExtraction, str | None]:
    """Infer a date only when a neighboring flight proves the connection."""

    if extraction.departure_date is not None or extraction.starts_at is not None:
        return extraction, None
    departure = extraction.departure_airport
    if not departure or not extraction.departure_time_local:
        return extraction, None

    def route(item: Any) -> tuple[str | None, str | None]:
        metadata = getattr(item, "metadata_json", {}) or {}
        if not isinstance(metadata, Mapping):
            return None, None
        return (
            str(metadata.get("departure_airport") or "").upper() or None,
            str(metadata.get("arrival_airport") or "").upper() or None,
        )

    def build(day: date) -> tuple[datetime | None, datetime | None]:
        arrival_clock = extraction.arrival_time_local
        arrival_airport = extraction.arrival_airport
        starts_at = (
            local_airport_datetime_for_clock(day, extraction.departure_time_local, departure)
            if extraction.departure_time_local
            else None
        )
        ends_at = extraction.ends_at
        if ends_at is None and starts_at is not None and arrival_clock and arrival_airport:
            # ponytail: infer only a unique sub-24-hour flight; longer/ambiguous legs need evidence.
            arrivals = [
                value
                for offset in (-1, 0, 1, 2)
                if (
                    value := local_airport_datetime_for_clock(
                        day + timedelta(days=offset), arrival_clock, arrival_airport
                    )
                )
                is not None
                and timedelta(0) < value - starts_at < timedelta(hours=24)
            ]
            ends_at = arrivals[0] if len(arrivals) == 1 else None
        return starts_at, ends_at

    previous = [
        item
        for item in items
        if getattr(item, "kind", None) is TripItemKind.FLIGHT
        and getattr(item, "ends_at", None) is not None
        and route(item)[1] == departure
    ]
    candidates = []
    for previous_item in previous:
        previous_arrival = route(previous_item)[1]
        anchor = local_airport_date(previous_item.ends_at, previous_arrival)
        starts_at, ends_at = build(anchor)
        if starts_at is not None and starts_at < previous_item.ends_at:
            anchor += timedelta(days=1)
            starts_at, ends_at = build(anchor)
        if starts_at is None or not timedelta(0) < starts_at - previous_item.ends_at <= timedelta(
            hours=24
        ):
            continue
        if ends_at is not None and not timedelta(0) < ends_at - starts_at < timedelta(hours=24):
            continue
        candidates.append((previous_item, anchor, starts_at, ends_at))
    if len(candidates) == 1:
        previous_item, anchor, starts_at, ends_at = candidates[0]
        updates: dict[str, Any] = {"departure_date": anchor}
        if starts_at is not None:
            updates["starts_at"] = starts_at
        if ends_at is not None:
            updates["ends_at"] = ends_at
        return extraction.model_copy(update=updates), f"after {_flight_label(previous_item)}"

    return extraction, None


def _flight_label(item: Any) -> str:
    return str(getattr(item, "external_id", None) or getattr(item, "title", None) or "neighbor")


async def _reconcile_trip_connections(repo: Repository, tenant_id: UUID, trip: Any) -> None:
    """Fill date-less items after a later leg supplies the connecting arrival."""

    items = await repo.list_trip_items(tenant_id, trip.id)
    for item in items:
        if getattr(item, "kind", None) is not TripItemKind.FLIGHT:
            continue
        raw_metadata = getattr(item, "metadata_json", {}) or {}
        if not isinstance(raw_metadata, Mapping):
            continue
        metadata = dict(raw_metadata)
        try:
            candidate = ReservationExtraction(
                kind=TripItemKind.FLIGHT,
                title=item.title,
                provider=item.provider,
                external_id=item.external_id,
                departure_airport=metadata.get("departure_airport"),
                arrival_airport=metadata.get("arrival_airport"),
                departure_date=(
                    date.fromisoformat(str(metadata["departure_date"]))
                    if metadata.get("departure_date")
                    else None
                ),
                departure_time_local=metadata.get("departure_time_local"),
                arrival_time_local=metadata.get("arrival_time_local"),
                starts_at=item.starts_at,
                ends_at=item.ends_at,
            )
        except (TypeError, ValueError):
            continue
        inferred, reason = _infer_continuation_flight(candidate, items)
        if not reason:
            continue
        if inferred.starts_at is not None:
            item.starts_at = inferred.starts_at
        if inferred.ends_at is not None:
            item.ends_at = inferred.ends_at
        metadata.update(
            {
                "departure_date": (
                    inferred.departure_date.isoformat()
                    if inferred.departure_date is not None
                    else None
                ),
                "date_inferred": True,
                "date_inference_reason": reason,
            }
        )
        item.metadata_json = metadata
        item.updated_at = datetime.now(UTC)
        if inferred.departure_date is not None:
            trip.starts_on = min(trip.starts_on, inferred.departure_date)
        if inferred.ends_at is not None:
            trip.ends_on = max(
                trip.ends_on,
                local_airport_date(inferred.ends_at, inferred.arrival_airport),
            )


def _request_thread_id(request: GraphRequest) -> str:
    candidate = request.payload.get("thread_id")
    text = str(candidate).strip() if candidate is not None else ""
    return text[:300] or request.request_id[:300]


def _uuid(value: Any, field_name: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if value is None:
        raise ValueError(f"{field_name} is required")
    try:
        return UUID(str(value))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"{field_name} must be a UUID") from exc


def _optional_uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except (TypeError, ValueError, AttributeError):
        return None


def _maybe_uuid(value: Any) -> UUID | None:
    try:
        return _uuid(value, "id")
    except ValueError:
        return None


def _request_trip_id(request: GraphRequest, *, required: bool) -> UUID | None:
    value = request.trip_id or request.payload.get("trip_id")
    if value is None:
        if required:
            raise ValueError("trip_id is required")
        return None
    return _uuid(value, "trip_id")


def _request_user_id(request: GraphRequest) -> UUID | None:
    return _maybe_uuid(request.user_id)


def _payload_id(payload: Mapping[str, object], *keys: str) -> str | None:
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return None


def _payload_ids(payload: Mapping[str, object], key: str) -> list[str]:
    value = payload.get(key)
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value if item is not None][:100]


def _state_ids(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item) for item in value if item is not None][:100]


def _resolve_changed_item(payload: Mapping[str, object], items: Sequence[Any]) -> UUID | None:
    candidate = _payload_id(payload, "changed_item_id", "item_id", "trip_item_id")
    if candidate:
        try:
            candidate_uuid = UUID(candidate)
        except ValueError as exc:
            raise ValueError("changed_item_id must be a UUID") from exc
        if any(item.id == candidate_uuid for item in items):
            return candidate_uuid
        raise NotFoundError(f"changed item {candidate_uuid} is not in trip scope")
    flight_number = (
        str(payload.get("flight_number") or payload.get("subject") or "").strip().casefold()
    )
    if not flight_number:
        return None
    for item in items:
        metadata = item.metadata_json if isinstance(item.metadata_json, Mapping) else {}
        values = {str(item.external_id or ""), str(metadata.get("flight_number") or ""), item.title}
        if any(flight_number == value.casefold() for value in values if value):
            return item.id
    return None


def _payload_delay(payload: Mapping[str, object]) -> int | float | str | None:
    value = payload.get("delay_minutes")
    if value is not None:
        return value if isinstance(value, (int, float, str)) else None
    observation = payload.get("observation")
    if isinstance(observation, Mapping):
        value = observation.get("delay_minutes")
        return value if isinstance(value, (int, float, str)) else None
    return None


def _payload_datetime(payload: Mapping[str, object], *keys: str) -> datetime | None:
    for key in keys:
        value = payload.get(key)
        parsed = _parse_datetime(value)
        if parsed is not None:
            return parsed
    observation = payload.get("observation")
    if isinstance(observation, Mapping):
        for key in keys:
            parsed = _parse_datetime(observation.get(key))
            if parsed is not None:
                return parsed
    return None


def _parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _is_delay_signal(payload: Mapping[str, object], impact: ImpactAnalysis) -> bool:
    delay = _payload_delay(payload)
    if delay is not None:
        try:
            return float(delay) > 0
        except (TypeError, ValueError):
            return False
    observed = _payload_datetime(payload, "actual_arrival_at", "observed_arrival_at", "arrival_at")
    return observed is not None and impact.projected_arrival_at is not None


def _json_safe(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _normalize_phone(value: object) -> str:
    text = str(value or "").strip()
    if text.startswith("+"):
        digits = "+" + "".join(character for character in text[1:] if character.isdigit())
    else:
        digits = "".join(character for character in text if character.isdigit())
    return digits if len(digits.lstrip("+")) >= 7 else ""


__all__ = ["ApplicationCoordinator", "SessionFactory"]
