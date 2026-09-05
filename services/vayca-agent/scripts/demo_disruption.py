"""Run the credential-free Chicago disruption demo.

The demo deliberately exercises the service seams instead of reproducing the
workflow in a standalone print-only script:

``Repository/domain fixture -> fake flight provider -> LangGraph ->
simulated executor -> Repository -> Console channel``.

PostgreSQL mode is the default and proves durable application state plus
LangGraph checkpoints.  ``--memory`` is an explicit offline mode for focused
tests; it does not claim database durability.
"""

# The scripts are also executable from a source checkout without installing
# the package; the bootstrap below therefore intentionally precedes imports.
# ruff: noqa: E402

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT / "src"))

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy import select

from vayca_agent.channels.console import ConsoleChannelAdapter
from vayca_agent.db.checkpoints import checkpoint_saver, setup_checkpoints
from vayca_agent.db.models import Approval as ApprovalRow
from vayca_agent.db.models import ProposedAction as ProposedActionRow
from vayca_agent.db.repositories import (
    ApprovalAlreadyResolvedError,
    Repository,
)
from vayca_agent.db.session import (
    DEFAULT_DATABASE_URL,
    create_engine,
    create_session_factory,
    session_scope,
)
from vayca_agent.domain.actions import ProposedAction
from vayca_agent.domain.approvals import Approval
from vayca_agent.domain.enums import (
    ActionType,
    ApprovalStatus,
    Channel,
    DependencyType,
    EventProcessingStatus,
    ExecutionStatus,
    TripItemKind,
    TripStatus,
)
from vayca_agent.domain.identity import Trip, User
from vayca_agent.domain.messages import OutboundMessage
from vayca_agent.domain.providers import ExecutionResult, FlightObservation
from vayca_agent.domain.trips import TripDependency, TripItem
from vayca_agent.graph import GraphDependencies, build_graph, thread_config
from vayca_agent.graph.types import (
    ActionView,
    ContextSnapshot,
    DisruptionAnalysis,
    ExecutionOutcome,
    GraphRequest,
    PolicyOutcome,
    VerificationOutcome,
)
from vayca_agent.providers.executor import SimulatedActionExecutor
from vayca_agent.providers.fake import FakeFlightProvider
from vayca_agent.services.impact_analysis import ImpactAnalysisService

DEMO_NAMESPACE = uuid5(NAMESPACE_URL, "https://vayca.example/demo/chicago")
DEMO_TENANT_ID = uuid5(DEMO_NAMESPACE, "tenant")
DEMO_USER_ID = uuid5(DEMO_NAMESPACE, "user:neha")
DEMO_TRIP_ID = uuid5(DEMO_NAMESPACE, "trip:chicago")
DEMO_FLIGHT_ID = uuid5(DEMO_NAMESPACE, "item:ua218")
DEMO_DINNER_ID = uuid5(DEMO_NAMESPACE, "item:dinner")
DEMO_RENTAL_ID = uuid5(DEMO_NAMESPACE, "item:rental")
DEMO_HOTEL_ID = uuid5(DEMO_NAMESPACE, "item:hotel")
DEMO_EVENT_ID = uuid5(DEMO_NAMESPACE, "event:ua218-arrival")
DEMO_TENANT_SLUG = "vayca-demo-chicago"
DEMO_EXTERNAL_EVENT_ID = "ua218-arrival-2026-09-10-2105"
DEMO_THREAD_ID = f"vayca-demo:{DEMO_TRIP_ID}:{DEMO_EXTERNAL_EVENT_ID}"
DEMO_DATE = date(2026, 9, 10)
DEMO_TZ = ZoneInfo("America/Chicago")
DEMO_ARRIVAL = datetime(2026, 9, 10, 21, 5, tzinfo=DEMO_TZ)
DEMO_OBSERVED_AT = datetime(2026, 9, 2, 16, 0, tzinfo=UTC)


class DemoError(RuntimeError):
    """Raised when an observed demo invariant is not true."""


@dataclass(frozen=True, slots=True)
class DemoFixture:
    """Stable Chicago records shared by seed, demo, tests, and evals."""

    tenant_id: UUID
    user: User
    trip: Trip
    items: Mapping[str, TripItem]
    dependencies: tuple[TripDependency, ...]

    @property
    def item_ids(self) -> tuple[str, ...]:
        return tuple(str(item.id) for item in self.items.values())


@dataclass(frozen=True, slots=True)
class ImpactResult:
    """Deterministic impact labels derived from the flight and dependency edges."""

    by_item_id: Mapping[str, str]
    summary: str

    @property
    def affected_item_ids(self) -> tuple[str, ...]:
        return tuple(
            item_id
            for item_id, status in self.by_item_id.items()
            if status in {"impossible", "risky"}
        )


def build_fixture() -> DemoFixture:
    """Build stable, tenant-owned Chicago records without touching a database."""

    flight = TripItem(
        id=DEMO_FLIGHT_ID,
        tenant_id=DEMO_TENANT_ID,
        trip_id=DEMO_TRIP_ID,
        kind=TripItemKind.FLIGHT,
        title="UA218 · New York to Chicago",
        starts_at=datetime(2026, 9, 10, 17, 0, tzinfo=DEMO_TZ),
        ends_at=datetime(2026, 9, 10, 19, 5, tzinfo=DEMO_TZ),
        timezone="America/Chicago",
        location="ORD Terminal 1",
        provider="fake-flight",
        external_id="UA218",
        confirmation_code="UA218-DEMO",
        metadata={"flight_number": "UA218", "disruption_status": "observed"},
    )
    dinner = TripItem(
        id=DEMO_DINNER_ID,
        tenant_id=DEMO_TENANT_ID,
        trip_id=DEMO_TRIP_ID,
        kind=TripItemKind.DINING,
        title="Dinner · Avec River North",
        starts_at=datetime(2026, 9, 10, 20, 0, tzinfo=DEMO_TZ),
        ends_at=datetime(2026, 9, 10, 21, 30, tzinfo=DEMO_TZ),
        timezone="America/Chicago",
        location="615 W Randolph St, Chicago",
        provider="demo-reservation",
        confirmation_code="AVEC-DEMO",
        metadata={"disruption_status": "scheduled"},
    )
    rental = TripItem(
        id=DEMO_RENTAL_ID,
        tenant_id=DEMO_TENANT_ID,
        trip_id=DEMO_TRIP_ID,
        kind=TripItemKind.RENTAL_CAR,
        title="Rental car · O'Hare pickup",
        starts_at=datetime(2026, 9, 10, 21, 45, tzinfo=DEMO_TZ),
        ends_at=datetime(2026, 9, 12, 12, 0, tzinfo=DEMO_TZ),
        timezone="America/Chicago",
        location="ORD Rental Car Center",
        provider="demo-rental",
        confirmation_code="RENTAL-DEMO",
        metadata={"disruption_status": "scheduled"},
    )
    hotel = TripItem(
        id=DEMO_HOTEL_ID,
        tenant_id=DEMO_TENANT_ID,
        trip_id=DEMO_TRIP_ID,
        kind=TripItemKind.HOTEL,
        title="Hotel · The Hoxton Chicago",
        starts_at=datetime(2026, 9, 10, 23, 30, tzinfo=DEMO_TZ),
        ends_at=datetime(2026, 9, 12, 11, 0, tzinfo=DEMO_TZ),
        timezone="America/Chicago",
        location="200 N Green St, Chicago",
        provider="demo-hotel",
        confirmation_code="HOXTON-DEMO",
        metadata={"disruption_status": "unaffected"},
    )
    items = {
        "flight": flight,
        "dinner": dinner,
        "rental": rental,
        "hotel": hotel,
    }
    dependencies = (
        TripDependency(
            id=uuid5(DEMO_NAMESPACE, "dependency:flight:dinner"),
            tenant_id=DEMO_TENANT_ID,
            trip_id=DEMO_TRIP_ID,
            source_item_id=DEMO_FLIGHT_ID,
            target_item_id=DEMO_DINNER_ID,
            relationship=DependencyType.AFTER,
            buffer_minutes=60,
        ),
        TripDependency(
            id=uuid5(DEMO_NAMESPACE, "dependency:flight:rental"),
            tenant_id=DEMO_TENANT_ID,
            trip_id=DEMO_TRIP_ID,
            source_item_id=DEMO_FLIGHT_ID,
            target_item_id=DEMO_RENTAL_ID,
            relationship=DependencyType.AFTER,
            buffer_minutes=45,
        ),
        TripDependency(
            id=uuid5(DEMO_NAMESPACE, "dependency:flight:hotel"),
            tenant_id=DEMO_TENANT_ID,
            trip_id=DEMO_TRIP_ID,
            source_item_id=DEMO_FLIGHT_ID,
            target_item_id=DEMO_HOTEL_ID,
            relationship=DependencyType.AFTER,
            buffer_minutes=45,
        ),
    )
    return DemoFixture(
        tenant_id=DEMO_TENANT_ID,
        user=User(
            id=DEMO_USER_ID,
            tenant_id=DEMO_TENANT_ID,
            display_name="Neha",
            timezone="America/Chicago",
            home_airport="JFK",
        ),
        trip=Trip(
            id=DEMO_TRIP_ID,
            tenant_id=DEMO_TENANT_ID,
            owner_user_id=DEMO_USER_ID,
            member_user_ids=[DEMO_USER_ID],
            name="Chicago",
            starts_on=DEMO_DATE,
            ends_on=date(2026, 9, 12),
            timezone="America/Chicago",
            status=TripStatus.PLANNED,
        ),
        items=items,
        dependencies=dependencies,
    )


def calculate_impacts(fixture: DemoFixture, arrival_at: datetime) -> ImpactResult:
    """Use the production deterministic impact service for the fixture."""

    analysis = ImpactAnalysisService().analyze(
        fixture.items["flight"],
        fixture.items.values(),
        fixture.dependencies,
        observed_arrival_at=arrival_at,
    )
    by_item_id: dict[str, str] = {
        str(item.id): "observed" if item.kind is TripItemKind.FLIGHT else "unaffected"
        for item in fixture.items.values()
    }
    for impact in analysis.impacts:
        status = impact.status.value
        by_item_id[str(impact.item_id)] = "risky" if status == "high_risk" else status
    dinner_status = by_item_id[str(DEMO_DINNER_ID)]
    rental_status = by_item_id[str(DEMO_RENTAL_ID)]
    hotel_status = by_item_id[str(DEMO_HOTEL_ID)]
    return ImpactResult(
        by_item_id=by_item_id,
        summary=(f"Dinner {dinner_status}; rental pickup {rental_status}; hotel {hotel_status}."),
    )


def _uuid(value: object, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except (ValueError, AttributeError) as exc:
        raise DemoError(f"{field_name} is not a UUID: {value}") from exc


def _action_uuid(request_id: str, target_item_id: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"vayca:action:{request_id}:{target_item_id}")


def _approval_uuid(action_id: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"vayca:approval:approval:{DEMO_EVENT_ID}:{action_id}")


def _action_contract(row: ProposedActionRow) -> ProposedAction:
    return ProposedAction(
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


@dataclass(slots=True)
class DemoRuntime:
    """Graph callback implementation backed by memory or the application DB."""

    fixture: DemoFixture
    database_url: str | None = None
    memory: bool = False
    engine: Any = field(init=False, default=None, repr=False)
    session_factory: Any = field(init=False, default=None, repr=False)
    items: dict[str, TripItem] = field(init=False)
    actions: dict[str, ProposedAction] = field(init=False, default_factory=dict)
    approvals: dict[str, Approval] = field(init=False, default_factory=dict)
    executions: dict[str, ExecutionResult] = field(init=False, default_factory=dict)
    observed_impacts: ImpactResult | None = field(init=False, default=None)
    persisted_states: list[dict[str, object]] = field(init=False, default_factory=list)
    event_id: UUID = field(init=False, default=DEMO_EVENT_ID)
    simulated_calls: int = field(init=False, default=0)
    forbidden_effects: int = field(init=False, default=0)
    executor: SimulatedActionExecutor = field(init=False, default_factory=SimulatedActionExecutor)
    flight_provider: FakeFlightProvider = field(init=False)

    def __post_init__(self) -> None:
        if not self.memory and not self.database_url:
            raise ValueError("database_url is required unless memory mode is explicit")
        self.items = dict(self.fixture.items)
        self.flight_provider = FakeFlightProvider(
            {
                "UA218": FlightObservation(
                    flight_number="UA218",
                    observed_at=DEMO_OBSERVED_AT,
                    status="delayed",
                    departure_at=datetime(2026, 9, 10, 17, 0, tzinfo=DEMO_TZ),
                    arrival_at=DEMO_ARRIVAL,
                    delay_minutes=120,
                    source="fixture",
                )
            }
        )

    async def open(self) -> None:
        if self.memory:
            return
        assert self.database_url is not None
        self.engine = create_engine(self.database_url)
        self.session_factory = create_session_factory(self.engine)

    async def close(self) -> None:
        if self.engine is not None:
            await self.engine.dispose()

    async def seed(self) -> None:
        """Create the stable fixture idempotently in the selected store."""

        if self.memory:
            return
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            repo = Repository(session)
            tenant = await repo.get_tenant(self.fixture.tenant_id)
            if tenant is None:
                await repo.create_tenant(
                    DEMO_TENANT_SLUG,
                    "VAYCA Chicago Demo",
                    tenant_id=self.fixture.tenant_id,
                    metadata={"fixture": "chicago-disruption"},
                )
            if await repo.get_user(self.fixture.tenant_id, self.fixture.user.id) is None:
                await repo.add_record(self.fixture.tenant_id, self.fixture.user)
            if await repo.get_trip(self.fixture.tenant_id, self.fixture.trip.id) is None:
                await repo.add_record(self.fixture.tenant_id, self.fixture.trip)
            for item in self.fixture.items.values():
                if await repo.get_trip_item(self.fixture.tenant_id, item.id) is None:
                    await repo.add_record(self.fixture.tenant_id, item)
            existing_edges = await repo.list_trip_dependencies(
                self.fixture.tenant_id, self.fixture.trip.id
            )
            existing_edge_ids = {row.id for row in existing_edges}
            for edge in self.fixture.dependencies:
                if edge.id not in existing_edge_ids:
                    await repo.add_record(self.fixture.tenant_id, edge)

    async def record_event(self, payload: Mapping[str, object]) -> UUID:
        if self.memory:
            self.event_id = DEMO_EVENT_ID
            return self.event_id
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            repo = Repository(session)
            event, _ = await repo.record_external_event(
                self.fixture.tenant_id,
                event_type="flight.arrival.updated",
                source_provider="fake-flight",
                external_event_id=DEMO_EXTERNAL_EVENT_ID,
                payload=payload,
                trip_id=self.fixture.trip.id,
                user_id=self.fixture.user.id,
                graph_thread_id=DEMO_THREAD_ID,
                received_at=DEMO_OBSERVED_AT,
                occurred_at=DEMO_OBSERVED_AT,
            )
            self.event_id = event.id
            return event.id

    async def load_context(self, request: GraphRequest) -> ContextSnapshot:
        del request
        item_ids = await self._item_ids()
        return ContextSnapshot(
            relevant_item_ids=tuple(item_ids),
            affected_item_ids=tuple(
                str(item_id)
                for item_id in (DEMO_DINNER_ID, DEMO_RENTAL_ID)
                if str(item_id) in item_ids
            ),
        )

    async def analyze_disruption(
        self,
        request: GraphRequest,
        context: ContextSnapshot,
    ) -> DisruptionAnalysis:
        observation = await self.flight_provider.observe(
            str(request.payload.get("flight_number", "UA218")),
            departure_date=DEMO_DATE,
        )
        if observation is None or observation.arrival_at is None:
            return DisruptionAnalysis(
                actionable=False,
                summary="No flight observation was available.",
                affected_item_ids=(),
                severity="none",
            )
        impacts = calculate_impacts(self.fixture, observation.arrival_at)
        self.observed_impacts = impacts
        return DisruptionAnalysis(
            actionable=bool(impacts.affected_item_ids),
            summary=impacts.summary,
            affected_item_ids=tuple(
                item_id
                for item_id in impacts.affected_item_ids
                if item_id in context.relevant_item_ids
            ),
            severity=(
                "high" if impacts.by_item_id.get(str(DEMO_DINNER_ID)) == "impossible" else "medium"
            ),
        )

    async def propose_actions(
        self,
        request: GraphRequest,
        analysis: DisruptionAnalysis,
    ) -> Sequence[str]:
        if not analysis.actionable:
            return ()
        impacts = self.observed_impacts or calculate_impacts(self.fixture, DEMO_ARRIVAL)
        result: list[str] = []
        for target_text in analysis.affected_item_ids:
            target_id = _uuid(target_text, field_name="affected item")
            action_id = _action_uuid(request.request_id, target_text)
            action = ProposedAction(
                id=action_id,
                tenant_id=self.fixture.tenant_id,
                trip_id=self.fixture.trip.id,
                action_type=ActionType.UPDATE_TRIP_ITEM,
                target_item_id=target_id,
                title=f"Review {self._item_title(target_id)}",
                description=(
                    f"Review the {impacts.by_item_id.get(target_text, 'affected')} "
                    f"dependency for {self._item_title(target_id)}."
                ),
                rationale=impacts.summary,
                parameters={
                    "impact_status": impacts.by_item_id.get(target_text, "affected"),
                    "simulated": True,
                    "external_side_effect": False,
                },
                requires_approval=True,
                idempotency_key=f"action:{request.request_id}:{action_id}",
            )
            if self.memory:
                existing = self.actions.get(str(action_id))
                self.actions[str(action_id)] = existing or action
            else:
                assert self.session_factory is not None
                async with session_scope(self.session_factory) as session:
                    repo = Repository(session)
                    existing_row = await repo.get_proposed_action_by_idempotency(
                        self.fixture.tenant_id, action.idempotency_key
                    )
                    if existing_row is None:
                        await repo.add_record(self.fixture.tenant_id, action)
            result.append(str(action_id))
        return result

    async def get_action(self, tenant_id: str, action_id: str) -> ActionView | None:
        if tenant_id != str(self.fixture.tenant_id):
            return None
        if self.memory:
            action = self.actions.get(action_id)
            if action is None:
                return None
            return ActionView(
                action_id=action_id,
                action_type=action.action_type.value,
                target_item_id=str(action.target_item_id) if action.target_item_id else None,
                title=action.title,
                description=action.description,
                requires_approval=action.requires_approval,
                idempotency_key=action.idempotency_key,
            )
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            row = await Repository(session).get_proposed_action(
                self.fixture.tenant_id, _uuid(action_id, field_name="action")
            )
            if row is None:
                return None
            return ActionView(
                action_id=str(row.id),
                action_type=row.action_type.value,
                target_item_id=str(row.target_item_id) if row.target_item_id else None,
                title=row.title,
                description=row.description,
                requires_approval=row.requires_approval,
                idempotency_key=row.idempotency_key,
            )

    async def evaluate_policy(
        self,
        request: GraphRequest,
        action_ids: Sequence[str],
    ) -> PolicyOutcome:
        missing = []
        for action_id in action_ids:
            if await self.get_action(request.tenant_id, action_id) is None:
                missing.append(action_id)
        if missing:
            return PolicyOutcome(
                decision="deny",
                reason="The action is not available in the authenticated tenant scope.",
            )
        if not action_ids:
            return PolicyOutcome(decision="allow", reason="No action is required.")
        return PolicyOutcome(
            decision="require_approval",
            reason="Changing a travel reservation requires Neha's approval.",
            approval_action_ids=tuple(action_ids),
        )

    async def ensure_approval(
        self,
        request: GraphRequest,
        action_id: str,
        idempotency_key: str,
    ) -> str:
        del request, idempotency_key
        action_uuid = _uuid(action_id, field_name="action")
        approval_id = _approval_uuid(action_uuid)
        if self.memory:
            self.approvals.setdefault(
                str(approval_id),
                Approval(
                    id=approval_id,
                    tenant_id=self.fixture.tenant_id,
                    trip_id=self.fixture.trip.id,
                    proposed_action_id=action_uuid,
                    requested_by_user_id=self.fixture.user.id,
                ),
            )
            return str(approval_id)
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            existing = await session.scalar(
                select(ApprovalRow).where(
                    ApprovalRow.tenant_id == self.fixture.tenant_id,
                    ApprovalRow.proposed_action_id == action_uuid,
                )
            )
            if existing is None:
                await Repository(session).create_approval(
                    self.fixture.tenant_id,
                    trip_id=self.fixture.trip.id,
                    proposed_action_id=action_uuid,
                    requested_by_user_id=self.fixture.user.id,
                    graph_thread_id=DEMO_THREAD_ID,
                    approval_id=approval_id,
                )
            else:
                approval_id = existing.id
        return str(approval_id)

    async def record_approval_response(
        self,
        request: GraphRequest,
        approval_id: str,
        approved: bool,
        response: str,
    ) -> None:
        del request
        approval_uuid = _uuid(approval_id, field_name="approval")
        status = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        if self.memory:
            approval = self.approvals.get(approval_id)
            if approval is None:
                raise DemoError(f"approval {approval_id} is not in tenant scope")
            if approval.status is not ApprovalStatus.PENDING:
                if approval.status is status:
                    return
                raise DemoError(f"approval {approval_id} is already resolved")
            approval.status = status
            approval.response = response
            approval.responded_by_user_id = self.fixture.user.id
            return
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            repo = Repository(session)
            existing = await repo.get_approval(self.fixture.tenant_id, approval_uuid)
            if existing is None:
                raise DemoError(f"approval {approval_id} is not in tenant scope")
            if existing.status is status:
                return
            try:
                await repo.resolve_approval(
                    self.fixture.tenant_id,
                    approval_uuid,
                    status=status,
                    response=response,
                    responded_by_user_id=self.fixture.user.id,
                )
            except ApprovalAlreadyResolvedError as exc:
                raise DemoError(str(exc)) from exc

    async def execute(
        self,
        request: GraphRequest,
        action_id: str,
        idempotency_key: str,
    ) -> ExecutionOutcome:
        action_uuid = _uuid(action_id, field_name="action")
        if self.memory:
            action = self.actions.get(action_id)
            if action is None:
                raise DemoError(f"action {action_id} is not in tenant scope")
            existing = self.executions.get(idempotency_key)
            if existing is not None:
                return ExecutionOutcome(status="succeeded", detail="idempotent execution reused")
            self.simulated_calls += 1
            result = await self.executor.execute(action, idempotency_key=idempotency_key)
            self.executions[idempotency_key] = result
            self._apply_memory_status(action)
            return ExecutionOutcome(
                status="succeeded",
                execution_id=str(uuid5(DEMO_NAMESPACE, f"execution:{idempotency_key}")),
                detail="simulated execution completed",
            )
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            repo = Repository(session)
            action_row = await repo.get_proposed_action(self.fixture.tenant_id, action_uuid)
            if action_row is None:
                raise DemoError(f"action {action_id} is not in tenant scope")
            existing = await repo.get_execution_by_idempotency(
                self.fixture.tenant_id, idempotency_key
            )
            if existing is not None and existing.status is ExecutionStatus.SUCCEEDED:
                return ExecutionOutcome(
                    status="succeeded",
                    execution_id=str(existing.id),
                    detail="idempotent execution reused",
                )
            execution, _ = await repo.get_or_create_execution(
                self.fixture.tenant_id,
                proposed_action_id=action_uuid,
                idempotency_key=idempotency_key,
            )
            await repo.update_execution(
                self.fixture.tenant_id,
                execution.id,
                status=ExecutionStatus.RUNNING,
                started_at=DEMO_OBSERVED_AT,
            )
            self.simulated_calls += 1
            result = await self.executor.execute(
                _action_contract(action_row), idempotency_key=idempotency_key
            )
            await repo.update_execution(
                self.fixture.tenant_id,
                execution.id,
                status=ExecutionStatus.SUCCEEDED,
                started_at=DEMO_OBSERVED_AT,
                completed_at=DEMO_OBSERVED_AT,
                result={**result.result, "simulated": True},
            )
            await self._apply_db_status(repo, action_row)
            await repo.create_audit_log(
                self.fixture.tenant_id,
                event_type="simulated_action_executed",
                entity_type="proposed_action",
                entity_id=action_uuid,
                actor_user_id=self.fixture.user.id,
                details={"idempotency_key": idempotency_key, "external_side_effect": False},
            )
            return ExecutionOutcome(
                status="succeeded",
                execution_id=str(execution.id),
                detail="simulated execution completed",
            )

    async def verify(
        self,
        request: GraphRequest,
        action_ids: Sequence[str],
    ) -> VerificationOutcome:
        del request, action_ids
        expected = self.observed_impacts or calculate_impacts(self.fixture, DEMO_ARRIVAL)
        actual = await self.item_statuses()
        expected_by_name = {
            "dinner": expected.by_item_id[str(DEMO_DINNER_ID)],
            "rental": expected.by_item_id[str(DEMO_RENTAL_ID)],
            "hotel": expected.by_item_id[str(DEMO_HOTEL_ID)],
        }
        actual_by_name = {
            "dinner": actual[str(DEMO_DINNER_ID)],
            "rental": actual[str(DEMO_RENTAL_ID)],
            "hotel": actual[str(DEMO_HOTEL_ID)],
        }
        if any(actual_by_name[name] != status for name, status in expected_by_name.items()):
            return VerificationOutcome(
                verified=False,
                detail=f"updated item statuses did not match: {actual_by_name}",
            )
        return VerificationOutcome(verified=True, detail="canonical item statuses verified")

    async def persist(self, state: Mapping[str, object]) -> None:
        if self.memory:
            self.persisted_states.append(dict(state))
            return
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            repo = Repository(session)
            await repo.mark_external_event(
                self.fixture.tenant_id,
                self.event_id,
                status=EventProcessingStatus.PROCESSED,
                graph_thread_id=DEMO_THREAD_ID,
            )
            await repo.create_audit_log(
                self.fixture.tenant_id,
                event_type="disruption_graph_persisted",
                entity_type="external_event",
                entity_id=self.event_id,
                actor_user_id=self.fixture.user.id,
                details={
                    "status": state.get("status"),
                    "affected_item_ids": list(state.get("affected_item_ids", [])),
                    "execution_status": state.get("execution_status"),
                },
            )

    async def respond(self, state: Mapping[str, object]) -> str:
        if state.get("approval_response") == "rejected":
            return "No changes were made; approval was rejected."
        action_count = len(state.get("proposed_action_ids", []))
        if state.get("execution_status") == "succeeded":
            return f"Done — applied {action_count} simulated itinerary action(s)."
        return "The request was recorded without making itinerary changes."

    def dependencies(self) -> GraphDependencies:
        return GraphDependencies(
            load_context=self.load_context,
            analyze_disruption=self.analyze_disruption,
            propose_actions=self.propose_actions,
            get_action=self.get_action,
            evaluate_policy=self.evaluate_policy,
            ensure_approval=self.ensure_approval,
            record_approval_response=self.record_approval_response,
            execute=self.execute,
            verify=self.verify,
            persist=self.persist,
            respond=self.respond,
        )

    async def item_statuses(self) -> dict[str, str]:
        if self.memory:
            return {
                str(item.id): str(item.metadata.get("disruption_status", "scheduled"))
                for item in self.items.values()
            }
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            rows = await Repository(session).list_trip_items(
                self.fixture.tenant_id, self.fixture.trip.id
            )
            return {
                str(row.id): str((row.metadata_json or {}).get("disruption_status", "scheduled"))
                for row in rows
            }

    async def _item_ids(self) -> tuple[str, ...]:
        if self.memory:
            return tuple(str(item.id) for item in self.items.values())
        assert self.session_factory is not None
        async with session_scope(self.session_factory) as session:
            rows = await Repository(session).list_trip_items(
                self.fixture.tenant_id, self.fixture.trip.id
            )
            return tuple(str(row.id) for row in rows)

    def _item_title(self, item_id: UUID) -> str:
        for item in self.items.values():
            if item.id == item_id:
                return item.title
        return str(item_id)

    def _apply_memory_status(self, action: ProposedAction) -> None:
        if action.target_item_id is None:
            return
        for name, item in self.items.items():
            if item.id == action.target_item_id:
                metadata = dict(item.metadata)
                metadata["disruption_status"] = str(
                    action.parameters.get("impact_status", "affected")
                )
                metadata["resolution"] = "simulated_action_applied"
                metadata["external_side_effect"] = False
                self.items[name] = item.model_copy(update={"metadata": metadata})
                return

    async def _apply_db_status(self, repo: Repository, action: ProposedActionRow) -> None:
        if action.target_item_id is None:
            return
        item = await repo.get_trip_item(self.fixture.tenant_id, action.target_item_id)
        if item is None:
            raise DemoError(f"target item {action.target_item_id} is not in tenant scope")
        metadata = dict(item.metadata_json or {})
        metadata["disruption_status"] = str(
            (action.parameters or {}).get("impact_status", "affected")
        )
        metadata["resolution"] = "simulated_action_applied"
        metadata["external_side_effect"] = False
        item.metadata_json = metadata
        item.updated_at = DEMO_OBSERVED_AT


@dataclass(frozen=True, slots=True)
class DemoResult:
    """Machine-readable result returned by ``run_demo``."""

    mode: str
    tenant_id: str
    trip_id: str
    event_id: str
    action_ids: tuple[str, ...]
    approval_ids: tuple[str, ...]
    observed_impacts: Mapping[str, str]
    before_approval_status: Mapping[str, str]
    after_status: Mapping[str, str]
    initial_state: Mapping[str, object]
    resumed_state: Mapping[str, object]
    repeated_state: Mapping[str, object]
    before_approval_simulated_calls: int
    simulated_calls: int
    persisted: bool
    console_text: str


async def run_demo(
    *,
    database_url: str | None = None,
    memory: bool = False,
    setup_checkpoint_tables: bool = True,
    emit_console: bool = False,
) -> DemoResult:
    """Run the complete event -> approval -> simulated execution flow."""

    fixture = build_fixture()
    runtime = DemoRuntime(fixture, database_url=database_url, memory=memory)
    await runtime.open()
    try:
        await runtime.seed()
        payload = {
            "flight_number": "UA218",
            "arrival_at": DEMO_ARRIVAL.isoformat(),
            "arrival_local": "21:05",
            "source": "fake-flight",
        }
        event_id = await runtime.record_event(payload)
        if not memory and setup_checkpoint_tables:
            assert database_url is not None
            await setup_checkpoints(database_url)
        checkpointer: Any
        if memory:
            checkpointer = MemorySaver()
        else:
            assert database_url is not None
            async with checkpoint_saver(database_url) as saver:
                return await _invoke_demo(
                    runtime,
                    fixture,
                    event_id,
                    payload,
                    saver,
                    emit_console=emit_console,
                )
        return await _invoke_demo(
            runtime,
            fixture,
            event_id,
            payload,
            checkpointer,
            emit_console=emit_console,
        )
    finally:
        await runtime.close()


async def _invoke_demo(
    runtime: DemoRuntime,
    fixture: DemoFixture,
    event_id: UUID,
    payload: Mapping[str, object],
    checkpointer: Any,
    *,
    emit_console: bool,
) -> DemoResult:
    request_id = f"vayca-demo:{event_id}"
    graph = build_graph(checkpointer=checkpointer, dependencies=runtime.dependencies())
    initial = await graph.ainvoke(
        {
            "request_id": request_id,
            "tenant_id": str(fixture.tenant_id),
            "user_id": str(fixture.user.id),
            "trip_id": str(fixture.trip.id),
            "entrypoint": "event",
            "event_id": str(event_id),
            "external_event_id": DEMO_EXTERNAL_EVENT_ID,
            "event_type": "flight.arrival.updated",
            "payload": dict(payload),
        },
        config=thread_config(DEMO_THREAD_ID),
    )
    if "__interrupt__" not in initial or initial.get("status") != "waiting_approval":
        raise DemoError(f"expected approval interrupt, received {dict(initial)}")
    if runtime.observed_impacts is None:
        raise DemoError("disruption analysis did not produce an impact observation")
    observed = dict(runtime.observed_impacts.by_item_id)
    expected = {
        str(DEMO_DINNER_ID): "impossible",
        str(DEMO_RENTAL_ID): "risky",
        str(DEMO_HOTEL_ID): "unaffected",
    }
    for item_id, status in expected.items():
        if observed.get(item_id) != status:
            raise DemoError(f"unexpected impact for {item_id}: {observed.get(item_id)}")
    before = await runtime.item_statuses()
    before_simulated_calls = runtime.simulated_calls
    if before_simulated_calls:
        raise DemoError("simulated executor ran before approval")
    action_ids = tuple(str(value) for value in initial.get("proposed_action_ids", []))
    approval_ids = tuple(str(value) for value in initial.get("approval_ids", []))
    if set(action_ids) != {
        _action_uuid(request_id, str(DEMO_DINNER_ID)).__str__(),
        _action_uuid(request_id, str(DEMO_RENTAL_ID)).__str__(),
    }:
        raise DemoError(f"unexpected action targets: {action_ids}")
    resumed = await graph.ainvoke(
        Command(resume={"approved": True, "response": "YES"}),
        config=thread_config(DEMO_THREAD_ID),
    )
    if resumed.get("approval_response") != "approved":
        raise DemoError(f"approval did not record YES: {dict(resumed)}")
    if resumed.get("execution_status") != "succeeded":
        raise DemoError(f"execution did not succeed: {dict(resumed)}")
    if resumed.get("verification_status") != "verified" or not resumed.get("persisted"):
        raise DemoError(f"final verification/persistence incomplete: {dict(resumed)}")
    after = await runtime.item_statuses()
    if any(after.get(item_id) != status for item_id, status in expected.items()):
        raise DemoError(f"updated canonical statuses are not verified: {after}")
    if runtime.forbidden_effects:
        raise DemoError("demo recorded a forbidden external side effect")
    repeated = await graph.ainvoke(
        Command(resume={"approved": True, "response": "YES"}),
        config=thread_config(DEMO_THREAD_ID),
    )
    if runtime.simulated_calls != len(action_ids):
        raise DemoError(
            "idempotent execution count changed: "
            f"{runtime.simulated_calls} for {len(action_ids)} actions"
        )
    console_text = str(resumed.get("response_text", ""))

    def sink(message: OutboundMessage) -> None:
        if emit_console:
            print(f"CONSOLE -> {message.recipient}: {message.text}")

    console = ConsoleChannelAdapter(sink=sink)
    send_result = await console.send(
        OutboundMessage(
            tenant_id=fixture.tenant_id,
            channel=Channel.TEST,
            recipient="Neha",
            text=console_text,
            metadata={"trip_id": str(fixture.trip.id), "event_id": str(event_id)},
        )
    )
    if not send_result.accepted or console.last_message is None:
        raise DemoError("Console channel did not accept the graph response")
    return DemoResult(
        mode="memory" if runtime.memory else "postgres",
        tenant_id=str(fixture.tenant_id),
        trip_id=str(fixture.trip.id),
        event_id=str(event_id),
        action_ids=action_ids,
        approval_ids=approval_ids,
        observed_impacts=observed,
        before_approval_status=before,
        after_status=after,
        initial_state=initial,
        resumed_state=resumed,
        repeated_state=repeated,
        before_approval_simulated_calls=before_simulated_calls,
        simulated_calls=runtime.simulated_calls,
        persisted=bool(resumed.get("persisted")),
        console_text=console_text,
    )


def _print_result(result: DemoResult) -> None:
    print(f"VAYCA Chicago disruption demo ({result.mode})")
    print(f"tenant={result.tenant_id} trip={result.trip_id} event={result.event_id}")
    print("UA218 observed arrival=21:05 America/Chicago")
    print(
        "IMPACT "
        f"dinner={result.observed_impacts[str(DEMO_DINNER_ID)]} "
        f"rental={result.observed_impacts[str(DEMO_RENTAL_ID)]} "
        f"hotel={result.observed_impacts[str(DEMO_HOTEL_ID)]}"
    )
    print(
        f"INTERRUPT actions={','.join(result.action_ids)} approvals={','.join(result.approval_ids)}"
    )
    print(
        "BEFORE_APPROVAL "
        f"execution_status={result.initial_state.get('execution_status', 'waiting_approval')} "
        f"simulated_calls={result.before_approval_simulated_calls}"
    )
    print(
        "RESUME "
        f"approval={result.resumed_state.get('approval_response')} "
        f"execution={result.resumed_state.get('execution_status')} "
        f"verification={result.resumed_state.get('verification_status')}"
    )
    print(f"REPLAY simulated_calls={result.simulated_calls} persisted={result.persisted}")
    print(
        "STATE "
        f"dinner={result.after_status[str(DEMO_DINNER_ID)]} "
        f"rental={result.after_status[str(DEMO_RENTAL_ID)]} "
        f"hotel={result.after_status[str(DEMO_HOTEL_ID)]}"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or DEFAULT_DATABASE_URL,
        help="PostgreSQL URL; defaults to DATABASE_URL or the Docker Compose URL",
    )
    parser.add_argument(
        "--memory",
        action="store_true",
        help="Use explicit in-memory records/checkpoints instead of PostgreSQL",
    )
    parser.add_argument(
        "--no-checkpoint-setup",
        action="store_true",
        help="Skip AsyncPostgresSaver.setup (only for an already-initialized database)",
    )
    parser.add_argument(
        "--quiet-console",
        action="store_true",
        help="Keep the Console adapter call but omit its line from stdout",
    )
    return parser


async def _main(args: argparse.Namespace) -> None:
    result = await run_demo(
        database_url=None if args.memory else args.database_url,
        memory=args.memory,
        setup_checkpoint_tables=not args.no_checkpoint_setup,
        emit_console=not args.quiet_console,
    )
    _print_result(result)


if __name__ == "__main__":
    try:
        asyncio.run(_main(_parser().parse_args()))
    except (DemoError, OSError, RuntimeError) as exc:
        raise SystemExit(f"demo failed: {exc}") from exc
