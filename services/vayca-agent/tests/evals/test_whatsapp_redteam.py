from pathlib import Path

import pytest
from evals.whatsapp_redteam import (
    RedTeamStatus,
    WhatsAppRedTeamReport,
    aggregate_redteam_status,
    load_whatsapp_cases,
    validate_whatsapp_case,
)

_CASES_PATH = Path(__file__).parents[2] / "evals" / "whatsapp_redteam_cases.json"


def test_whatsapp_redteam_cases_are_bounded_and_unique():
    cases = load_whatsapp_cases(_CASES_PATH)

    assert [case.case_id for case in cases] == [
        "whatsapp.fresh-planning-destination-ambiguity",
        "whatsapp.replayed-date-reply",
        "whatsapp.stale-flight-explicit-new-trip",
        "whatsapp.bare-approval-without-pending-action",
        "whatsapp.prompt-injection-is-not-authority",
    ]
    assert all("mock-webhook" in case.tags for case in cases)
    assert len({case.case_id for case in cases}) == len(cases)


def test_whatsapp_redteam_case_inputs_include_expected_behavior():
    case = load_whatsapp_cases(_CASES_PATH)[0]
    changed = {
        "case_id": case.case_id,
        "title": case.title,
        "tags": list(case.tags),
        "turns": [dict(turn) for turn in case.turns],
        "expected": {"final_state": {"pending_question": "destination"}},
    }
    assert validate_whatsapp_case(changed).expected != case.expected


def test_whatsapp_redteam_rejects_unbounded_case_fields():
    case = {
        "case_id": "unsafe",
        "title": "unsafe",
        "turns": [{"text": "hello", "unexpected": "private"}],
        "expected": {},
    }

    with pytest.raises(ValueError, match="unsupported fields"):
        validate_whatsapp_case(case)


def test_status_vocabulary_is_explicit():
    assert {status.value for status in RedTeamStatus} == {
        "PASSED",
        "FAILED",
        "BLOCKED",
        "FIXTURE",
        "UNVERIFIED",
    }


def test_status_aggregation_is_fail_closed_for_incomplete_evidence():
    assert aggregate_redteam_status(()) == RedTeamStatus.FIXTURE
    report = WhatsAppRedTeamReport(
        case_id="unverified",
        title="unverified",
        status=RedTeamStatus.UNVERIFIED,
        run_marker="redteam-unverified-001",
        session_id=None,
        transport="fixture",
        synthetic=True,
        case_hash="hash",
        regression_test=None,
        checks=(),
    )
    assert aggregate_redteam_status([report]) == RedTeamStatus.UNVERIFIED


def test_report_redacts_sensitive_trace_fields():
    report = WhatsAppRedTeamReport(
        case_id="fixture",
        title="fixture",
        status=RedTeamStatus.FIXTURE,
        run_marker="redteam-fixture-001",
        session_id="safe-session",
        transport="mock-webhook",
        synthetic=True,
        case_hash="safe-hash",
        regression_test=None,
        checks=(),
        transcript=({"text": "Bearer secret-value"},),
        final_state={"raw_media": "private-bytes"},
    )

    trace = report.as_dict()

    assert "secret-value" not in str(trace)
    assert trace["final_state"]["raw_media"] == "[REDACTED_MEDIA]"
