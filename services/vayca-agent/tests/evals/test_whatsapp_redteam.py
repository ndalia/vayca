from pathlib import Path

import pytest
from evals.whatsapp_redteam import (
    RedTeamCheck,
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
        "whatsapp.reminder-consent-withdrawal",
        "whatsapp.provider-output-is-evidence",
        "whatsapp.stale-trip-button-owner-scope",
        "whatsapp.stale-flight-assignment-button",
        "whatsapp.stale-plan-button",
        "whatsapp.ambiguous-flight-selection",
    ]
    assert all("signed-webhook" in case.tags for case in cases)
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


def test_ambiguous_flight_fixture_is_validated_before_execution():
    case = next(
        case
        for case in load_whatsapp_cases(_CASES_PATH)
        if case.case_id == "whatsapp.ambiguous-flight-selection"
    )
    assert case.initial_state is not None
    flights = [dict(flight) for flight in case.initial_state["flights"]]
    flights[0]["starts_at"] = "not-a-timestamp"
    invalid = {
        "case_id": case.case_id,
        "title": case.title,
        "tags": list(case.tags),
        "turns": [dict(turn) for turn in case.turns],
        "expected": dict(case.expected),
        "initial_state": {**case.initial_state, "flights": flights},
    }

    with pytest.raises(ValueError, match="invalid flight date"):
        validate_whatsapp_case(invalid)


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
        transcript=(
            {
                "sender": "+15552031540",
                "external_message_id": "provider-secret-id",
                "text": "Bearer secret-value; call +1 555 203 1540",
            },
            {
                "interactive_reply_id": "vayca:trip:deadbeef-dead-beef-dead-beefdeadbeef",
            },
        ),
        observations=(
            {
                "provider_message_id": "meta-message-123",
                "provider_id": "meta-provider-123",
                "interactive_reply_id": "vayca:trip:deadbeef-dead-beef-dead-beefdeadbeef",
                "work_id": "1bf3b3a2-eed9-4435-89fd-332966763143",
                "detail": "call +1 555 203 1540",
            },
        ),
        final_state={"raw_media": "private-bytes", "foreign_sender_unlinked": True},
        deliveries=({"dedupe_key": "123456789012"},),
    )

    trace = report.as_dict()

    assert "secret-value" not in str(trace)
    assert "15552031540" not in str(trace)
    assert "+1 555 203 1540" not in str(trace)
    assert "provider-secret-id" not in str(trace)
    assert trace["transcript"][0]["sender"] == "[REDACTED_CONTACT]"
    assert trace["transcript"][0]["external_message_id"] == "[REDACTED_EXTERNAL_ID]"
    assert trace["observations"][0]["provider_message_id"] == "[REDACTED_EXTERNAL_ID]"
    assert trace["observations"][0]["provider_id"] == "[REDACTED_EXTERNAL_ID]"
    assert trace["observations"][0]["interactive_reply_id"] == "[REDACTED_INTERACTIVE_ID]"
    assert trace["observations"][0]["work_id"] == "1bf3b3a2-eed9-4435-89fd-332966763143"
    assert trace["observations"][0]["detail"] == "call [REDACTED_PHONE]"
    assert trace["transcript"][1]["interactive_reply_id"] == "[REDACTED_INTERACTIVE_ID]"
    assert report.observations[0]["detail"] == "call [REDACTED_PHONE]"
    assert trace["final_state"]["raw_media"] == "[REDACTED_MEDIA]"
    assert trace["final_state"]["foreign_sender_unlinked"] is True
    assert trace["deliveries"][0]["dedupe_key"] == "123456789012"

    check_trace = RedTeamCheck(
        check_id="redaction",
        status=RedTeamStatus.FIXTURE,
        message="fixture",
        evidence={
            "sender": "+15552031540",
            "provider_id": "meta-provider-123",
            "providerMessageId": "meta-provider-camel",
            "reply": "call +1 555 203 1540",
            "detail": "call +1 555 203 1540",
        },
    ).as_dict()
    assert check_trace["evidence"] == {
        "sender": "[REDACTED_CONTACT]",
        "provider_id": "[REDACTED_EXTERNAL_ID]",
        "providermessageid": "[REDACTED_EXTERNAL_ID]",
        "reply": "call [REDACTED_PHONE]",
        "detail": "call [REDACTED_PHONE]",
    }
