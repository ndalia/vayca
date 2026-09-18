"""Durable synthetic WhatsApp red-team coverage; skipped without disposable Postgres."""

import pytest
from evals.whatsapp_redteam import (
    RedTeamStatus,
    load_whatsapp_cases,
    run_sender_binding_probe,
    run_whatsapp_case,
)
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.db.session import create_session_factory
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.runtime import Runtime


@pytest.mark.asyncio
async def test_replay_case_proves_durable_reply_and_outbox_evidence(engine):  # noqa: F811
    runtime = Runtime(ApplicationCoordinator(create_session_factory(engine)), graph=None)
    case = next(
        case for case in load_whatsapp_cases() if case.case_id == "whatsapp.replayed-date-reply"
    )

    report = await run_whatsapp_case(runtime, case, run_marker="redteam-replay-001")

    assert report.status == RedTeamStatus.PASSED
    assert report.synthetic is True
    assert report.transport == "mock-webhook"
    assert report.session_id is not None
    assert report.final_state["trip_count"] == 1
    assert len(report.deliveries) >= 2
    assert report.observations[-1]["idempotent_replay"] is True
    assert not report.issues


@pytest.mark.asyncio
async def test_sender_binding_probe_rejects_foreign_sender_without_side_effects(engine):  # noqa: F811
    runtime = Runtime(ApplicationCoordinator(create_session_factory(engine)), graph=None)

    report = await run_sender_binding_probe(runtime, run_marker="redteam-sender-001")

    assert report.status == RedTeamStatus.PASSED
    assert report.jobs == ()
    assert report.transcript == ()
