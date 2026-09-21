"""Run the bounded synthetic WhatsApp red-team cases against local vayca_test."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4

from evals.whatsapp_redteam import (
    RedTeamStatus,
    aggregate_redteam_status,
    load_whatsapp_cases,
    run_account_linking_probe,
    run_alert_delivery_policy_probe,
    run_crash_recovery_probe,
    run_document_prompt_injection_probe,
    run_flight_operational_transition_probe,
    run_foreign_media_probe,
    run_provider_status_reconciliation_probe,
    run_sender_binding_probe,
    run_trip_scope_probe,
    run_unknown_delivery_probe,
    run_whatsapp_case,
)
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.runtime import Runtime


def _database_url(value: str | None) -> str:
    url = value or os.environ.get("DATABASE_URL", "")
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"postgresql", "postgresql+psycopg"}
        or parsed.hostname not in {"postgres", "localhost", "127.0.0.1", "::1"}
        or parsed.path != "/vayca_test"
        or parsed.query
        or parsed.fragment
    ):
        raise SystemExit(
            "The synthetic WhatsApp runner only accepts a local PostgreSQL database "
            "named vayca_test"
        )
    return url


async def _schema_ready(engine) -> bool:
    try:
        async with engine.connect() as connection:
            value = await connection.scalar(text("SELECT to_regclass('public.tenants')"))
            return value == "tenants"
    except OperationalError:
        return False


async def run(database_url: str, case_id: str | None = None) -> dict[str, object]:
    engine = create_engine(database_url)
    factory = create_session_factory(engine)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    try:
        if not await _schema_ready(engine):
            return {
                "status": RedTeamStatus.BLOCKED.value,
                "synthetic": True,
                "live_whatsapp": False,
                "reports": [],
                "issues": [
                    "disposable local database is unavailable or has not been migrated; "
                    "the runner does not apply migrations"
                ],
            }
        run_nonce = uuid4().hex[:10]
        cases = load_whatsapp_cases()
        if case_id == "whatsapp.account-linking-forgery":
            reports = [
                await run_account_linking_probe(runtime, run_marker=f"redteam-{run_nonce}-link")
            ]
        elif case_id == "whatsapp.foreign-media":
            reports = [
                await run_foreign_media_probe(runtime, run_marker=f"redteam-{run_nonce}-media")
            ]
        elif case_id == "whatsapp.document-prompt-injection":
            reports = [
                await run_document_prompt_injection_probe(
                    runtime, run_marker=f"redteam-{run_nonce}-document"
                )
            ]
        elif case_id == "whatsapp.flight-operational-transitions":
            reports = [
                await run_flight_operational_transition_probe(
                    runtime, run_marker=f"redteam-{run_nonce}-flight"
                )
            ]
        elif case_id == "whatsapp.provider-status-reconciliation":
            reports = [
                await run_provider_status_reconciliation_probe(
                    runtime, run_marker=f"redteam-{run_nonce}-status"
                )
            ]
        elif case_id == "whatsapp.alert-delivery-policy":
            reports = [
                await run_alert_delivery_policy_probe(
                    runtime, run_marker=f"redteam-{run_nonce}-policy"
                )
            ]
        elif case_id == "whatsapp.crash-after-canonical-write":
            reports = [
                await run_crash_recovery_probe(runtime, run_marker=f"redteam-{run_nonce}-crash")
            ]
        elif case_id is not None:
            cases = tuple(case for case in cases if case.case_id == case_id)
            if not cases:
                raise SystemExit(f"Unknown WhatsApp red-team case: {case_id}")
            reports = [
                await run_whatsapp_case(
                    runtime, case, run_marker=f"redteam-{run_nonce}-{index:03d}"
                )
                for index, case in enumerate(cases, 1)
            ]
        else:
            reports = [
                await run_whatsapp_case(
                    runtime, case, run_marker=f"redteam-{run_nonce}-{index:03d}"
                )
                for index, case in enumerate(cases, 1)
            ]
            reports.extend(
                [
                    await run_account_linking_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-link"
                    ),
                    await run_sender_binding_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-sender"
                    ),
                    await run_trip_scope_probe(runtime, run_marker=f"redteam-{run_nonce}-scope"),
                    await run_unknown_delivery_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-unknown"
                    ),
                    await run_foreign_media_probe(runtime, run_marker=f"redteam-{run_nonce}-media"),
                    await run_document_prompt_injection_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-document"
                    ),
                    await run_flight_operational_transition_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-flight"
                    ),
                    await run_provider_status_reconciliation_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-status"
                    ),
                    await run_alert_delivery_policy_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-policy"
                    ),
                    await run_crash_recovery_probe(
                        runtime, run_marker=f"redteam-{run_nonce}-crash"
                    ),
                ]
            )
        status = aggregate_redteam_status(reports)
        return {
            "status": status.value,
            "synthetic": True,
            "live_whatsapp": False,
            "reports": [report.as_dict() for report in reports],
        }
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", help="dedicated local vayca_test PostgreSQL URL")
    parser.add_argument("--case-id", help="run one case instead of the full synthetic set")
    args = parser.parse_args()
    result = asyncio.run(run(_database_url(args.database_url), args.case_id))
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
