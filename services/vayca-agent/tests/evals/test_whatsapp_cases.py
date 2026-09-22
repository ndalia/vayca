import json
from datetime import date

from evals.whatsapp_cases import (
    EvidenceStatus,
    flexible_planning_case,
    itinerary_photo_case,
    redact_evidence,
    replay_local_case,
)


def test_whatsapp_case_has_stable_fixture_and_regression_link() -> None:
    case = flexible_planning_case()
    manifest = case.as_dict()

    assert manifest["case_id"] == "planning.flexible-month-without-flight"
    assert manifest["fixture_status"] == EvidenceStatus.FIXTURE.value
    assert manifest["fixture"]["traveler"]["name"] == "Synthetic traveler"
    assert manifest["fixture"]["flight_state"] == {"status": "not_assigned"}
    assert "test_duration_prefixed_creation_routes_without_a_flight" in manifest["regression_test"]


def test_local_replay_passes_and_keeps_live_boundaries_unverified() -> None:
    evidence = replay_local_case(
        flexible_planning_case(), reference_date=date(2026, 9, 20), marker="vayca-run-test-001"
    )

    assert evidence["status"] == EvidenceStatus.PASSED.value
    assert evidence["run_marker"] == "vayca-run-test-001"
    assert evidence["authz"]["status"] == EvidenceStatus.UNVERIFIED.value
    assert evidence["authz"]["expected"] == "owner_scoped"
    assert evidence["database"]["canonical_revision"]["status"] == EvidenceStatus.UNVERIFIED.value
    assert evidence["database"]["outbox"]["status"] == EvidenceStatus.UNVERIFIED.value
    assert evidence["live_whatsapp"]["status"] == EvidenceStatus.UNVERIFIED.value
    assert all(check["status"] == EvidenceStatus.PASSED.value for check in evidence["checks"])
    assert "flight details" not in evidence["transcript"][1]["text"].casefold()


def test_photo_case_links_owner_scope_and_outbox_regression() -> None:
    case = itinerary_photo_case()
    manifest = case.as_dict()

    assert manifest["messages"] == ["Give me photos of the itinerary"]
    assert manifest["expected"]["authz"] == "owner_scoped"
    assert manifest["expected"]["canonical_revision"] == "unchanged"
    assert manifest["expected"]["outbox"] == {"status": "queued", "count": 1}
    assert "test_photo_request_routes_to_the_existing_itinerary_flow" in manifest["regression_test"]


def test_photo_case_replay_passes_only_the_deterministic_route() -> None:
    evidence = replay_local_case(
        itinerary_photo_case(), reference_date=date(2026, 9, 20), marker="vayca-run-photo-001"
    )

    assert evidence["status"] == EvidenceStatus.PASSED.value
    assert evidence["run_marker"] == "vayca-run-photo-001"
    assert all(check["status"] == EvidenceStatus.PASSED.value for check in evidence["checks"])
    assert evidence["database"]["canonical_revision"]["status"] == EvidenceStatus.UNVERIFIED.value
    assert evidence["database"]["outbox"]["status"] == EvidenceStatus.UNVERIFIED.value


def test_case_run_markers_are_unique() -> None:
    case = flexible_planning_case()
    assert case.run_marker() != case.run_marker()


def test_redacted_evidence_removes_phone_secrets_and_media() -> None:
    redacted = redact_evidence(
        {
            "message": "Call +1 555 203 1540 with Bearer sk-secret-token-12345678.",
            "photo": b"private bytes",
        }
    )

    text = json.dumps(redacted)
    assert "555 203 1540" not in text
    assert "sk-secret-token-12345678" not in text
    assert redacted["photo"] == "[REDACTED_MEDIA]"
