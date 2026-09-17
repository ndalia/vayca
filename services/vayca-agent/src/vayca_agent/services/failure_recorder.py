"""Durable redacted failure occurrences and their asynchronous outbox events."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from vayca_agent.db.models import (
    AgentFailure,
    AgentRun,
    AuditLog,
    DomainEvent,
    RecommendationRequestRecord,
    Trip,
    User,
)
from vayca_agent.recommendation.failures import FailureObservation

logger = logging.getLogger(__name__)


def _uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


async def _scoped_id(session: Any, model: Any, tenant_id: UUID, value: Any) -> UUID | None:
    candidate = _uuid(value)
    if candidate is None:
        return None
    return await session.scalar(
        select(model.id).where(model.tenant_id == tenant_id, model.id == candidate)
    )


def row_packet(row: AgentFailure) -> dict[str, Any]:
    """Return a redacted DB row packet for Lab and GitHub consumers."""

    return {
        "id": str(row.id),
        "fingerprint": row.fingerprint,
        "category": row.category,
        "code": row.code,
        "stage": row.stage,
        "operation": row.operation,
        "provider": row.provider,
        "retryable": row.retryable,
        "status_code": row.status_code,
        "safe_context": dict(row.safe_context or {}),
        "occurrence_status": row.occurrence_status,
        "request_id": str(row.request_id) if row.request_id else None,
        "agent_run_id": str(row.agent_run_id) if row.agent_run_id else None,
        "recommendation_request_id": (
            str(row.recommendation_request_id) if row.recommendation_request_id else None
        ),
        "trip_id": str(row.trip_id) if row.trip_id else None,
        "user_id": str(row.user_id) if row.user_id else None,
        "correlation_id": str(row.correlation_id) if row.correlation_id else None,
        "causation_id": str(row.causation_id) if row.causation_id else None,
        "provenance": dict(row.provenance or {}),
        "redaction_status": row.redaction_status,
        "consent_version": row.consent_version,
        "lab_case_id": row.lab_case_id,
        "github_sync_status": row.github_sync_status,
        "github_issue_number": row.github_issue_number,
        "github_issue_url": row.github_issue_url,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def record_failure_observations(
    coordinator: Any,
    *,
    tenant_id: UUID,
    user_id: UUID | None = None,
    trip_id: UUID | None = None,
    run_id: UUID | str | None = None,
    request_id: UUID | str | None = None,
    recommendation_request_id: UUID | str | None = None,
    observations: Sequence[FailureObservation] = (),
    terminal_fingerprint: str | None = None,
    consent_version: str | None = None,
    raw_trace_ref: str | None = None,
) -> list[UUID]:
    """Write occurrence rows and failure outbox records in one transaction.

    The recorder is best-effort by design: a telemetry failure cannot turn a
    safe traveler response into another failure or recursively create an issue.
    """

    observations = [item for item in observations if isinstance(item, FailureObservation)]
    if not observations:
        return []
    factory = getattr(coordinator, "_unit_of_work", None)
    if not callable(factory):
        return []
    ids: list[UUID] = []
    try:
        async with factory() as uow:
            session = uow.session
            if session is None:
                return []
            scoped_user = await _scoped_id(session, User, tenant_id, user_id)
            scoped_trip = await _scoped_id(session, Trip, tenant_id, trip_id)
            scoped_run = await _scoped_id(session, AgentRun, tenant_id, run_id)
            scoped_recommendation = await _scoped_id(
                session, RecommendationRequestRecord, tenant_id, recommendation_request_id
            )
            correlation_id = _uuid(run_id) or _uuid(request_id)
            previous_id: UUID | None = None
            for observation in observations:
                row_id = uuid4()
                causation_id = observation.cause_id or previous_id
                row = AgentFailure(
                    id=row_id,
                    tenant_id=tenant_id,
                    fingerprint=observation.fingerprint,
                    category=observation.category.value,
                    code=observation.code,
                    stage=observation.stage,
                    operation=observation.operation,
                    provider=observation.provider,
                    retryable=observation.retryable,
                    status_code=observation.status_code,
                    provider_request_id=observation.provider_request_id,
                    safe_context=dict(observation.safe_context),
                    occurrence_status=(
                        "terminal"
                        if terminal_fingerprint == observation.fingerprint
                        else "observed"
                    ),
                    request_id=_uuid(request_id),
                    agent_run_id=scoped_run,
                    recommendation_request_id=scoped_recommendation,
                    trip_id=scoped_trip,
                    user_id=scoped_user,
                    correlation_id=correlation_id,
                    causation_id=causation_id,
                    provenance={
                        "source": "agent_boundary",
                        "schema_version": "v1",
                        "redacted": True,
                    },
                    redaction_status="redacted",
                    consent_version=consent_version,
                    raw_trace_ref=(raw_trace_ref if consent_version else None),
                )
                session.add(row)
                session.add(
                    DomainEvent(
                        id=uuid4(),
                        tenant_id=tenant_id,
                        actor_user_id=scoped_user,
                        event_type="agent.failure_observed",
                        aggregate_type="agent_failure",
                        aggregate_id=row_id,
                        payload={"failure": row_packet(row)},
                        schema_version="v1",
                        correlation_id=correlation_id,
                        causation_id=causation_id,
                        idempotency_key=f"agent-failure:{row_id}",
                        processing_status="pending",
                    )
                )
                session.add(
                    AuditLog(
                        id=uuid4(),
                        tenant_id=tenant_id,
                        actor_user_id=scoped_user,
                        event_type="agent.failure_observed",
                        entity_type="agent_failure",
                        entity_id=row_id,
                        details={
                            "fingerprint": observation.fingerprint,
                            "category": observation.category.value,
                            "code": observation.code,
                            "stage": observation.stage,
                            "operation": observation.operation,
                            "provider": observation.provider,
                            "terminal": terminal_fingerprint == observation.fingerprint,
                        },
                    )
                )
                ids.append(row_id)
                previous_id = row_id
            await session.flush()
    except Exception:
        logger.warning(
            "failure observation persistence failed",
            extra={"vayca_event": "failure_recording_failed"},
        )
        return []
    return ids


async def record_failure(
    coordinator: Any,
    *,
    tenant_id: UUID,
    observation: FailureObservation,
    **scope: Any,
) -> UUID | None:
    ids = await record_failure_observations(
        coordinator,
        tenant_id=tenant_id,
        observations=[observation],
        terminal_fingerprint=observation.fingerprint,
        **scope,
    )
    return ids[0] if ids else None


__all__ = ["record_failure", "record_failure_observations", "row_packet"]
