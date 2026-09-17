from uuid import uuid4

import pytest

from vayca_agent.recommendation.failures import (
    FailureCategory,
    FailureObservation,
)
from vayca_agent.services.failure_recorder import record_failure_observations


class Session:
    def __init__(self):
        self.added = []

    async def scalar(self, statement):
        return None

    def add(self, value):
        self.added.append(value)

    async def flush(self):
        return None


class UnitOfWork:
    def __init__(self):
        self.session = Session()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return None


class Coordinator:
    def __init__(self):
        self.uow = UnitOfWork()

    def _unit_of_work(self):
        return self.uow


@pytest.mark.asyncio
async def test_failure_recorder_writes_causal_redacted_rows_and_outbox_events():
    coordinator = Coordinator()
    child = FailureObservation(
        category=FailureCategory.NETWORK,
        code="provider_network",
        stage="provider",
        operation="places_search",
        provider="google_places",
        retryable=True,
        safe_context={"input_shape": "place_search"},
    )
    terminal = FailureObservation(
        category=FailureCategory.INTERNAL,
        code="recommendation_failed",
        stage="agent",
        operation="recommendations",
        provider="agent",
        cause_id=uuid4(),
        safe_context={"boundary": "recommendations"},
    )

    ids = await record_failure_observations(
        coordinator,
        tenant_id=uuid4(),
        user_id=uuid4(),
        trip_id=uuid4(),
        request_id=uuid4(),
        observations=[child, terminal],
        terminal_fingerprint=terminal.fingerprint,
    )

    assert len(ids) == 2
    failures = [
        item for item in coordinator.uow.session.added if item.__class__.__name__ == "AgentFailure"
    ]
    events = [
        item for item in coordinator.uow.session.added if item.__class__.__name__ == "DomainEvent"
    ]
    audits = [
        item for item in coordinator.uow.session.added if item.__class__.__name__ == "AuditLog"
    ]
    assert [item.occurrence_status for item in failures] == ["observed", "terminal"]
    assert failures[1].causation_id in {failures[0].id, terminal.cause_id}
    assert len(events) == len(audits) == 2
    assert all(event.payload["failure"]["redaction_status"] == "redacted" for event in events)
    assert all("message" not in event.payload["failure"] for event in events)
    assert all("secret" not in str(event.payload).casefold() for event in events)
