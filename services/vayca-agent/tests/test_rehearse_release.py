import json
from types import SimpleNamespace

import pytest
from scripts import rehearse_release

VERSIONS = {
    "commit": "a" * 40,
    "immutable": True,
    "prompt": "prompt-v1",
    "rubric": "traveler-quality-v2",
    "policy": "traveler-policy-v1",
    "schema_expected": "0025_evaluation_budget",
}


def _artifact(tmp_path, *, eligible=True):
    path = tmp_path / "release-version.json"
    path.write_text(
        json.dumps(
            {
                "format": "vayca-release-v1",
                "service": "vayca-agent",
                "version": "0.1.0",
                "versions": VERSIONS,
                "protected_traveler": {
                    "suite_id": "traveler-protected",
                    "case_ids": rehearse_release._protected_case_ids(),
                },
                "version_check": {
                    "unchanged": True,
                    "immutable_before": True,
                    "immutable_after": True,
                    "before": VERSIONS,
                    "after": VERSIONS,
                },
                "release_eligible": eligible,
            }
        )
    )
    return path


def test_local_rehearsal_writes_eligible_json_artifact(tmp_path, monkeypatch):
    monkeypatch.setattr(rehearse_release, "_versions", lambda: VERSIONS)
    monkeypatch.setattr(
        rehearse_release,
        "_run_checks",
        lambda _mode: SimpleNamespace(returncode=0),
    )

    artifact, result = rehearse_release.local_rehearsal(
        check_mode="all",
        artifact_path=tmp_path / "release-version.json",
    )

    assert result == 0
    assert artifact["release_eligible"] is True
    assert json.loads((tmp_path / "release-version.json").read_text()) == artifact
    assert artifact["hosted_deployment"] == "unverified"


def test_local_rehearsal_refuses_a_version_change_during_checks(tmp_path, monkeypatch):
    snapshots = iter((VERSIONS, {**VERSIONS, "commit": "b" * 40}))
    monkeypatch.setattr(rehearse_release, "_versions", lambda: next(snapshots))
    monkeypatch.setattr(
        rehearse_release,
        "_run_checks",
        lambda _mode: SimpleNamespace(returncode=0),
    )

    artifact, result = rehearse_release.local_rehearsal(
        check_mode="all",
        artifact_path=tmp_path / "release-version.json",
    )

    assert result == 1
    assert artifact["release_eligible"] is False
    assert artifact["version_check"]["unchanged"] is False


def test_base_url_allows_loopback_http_but_requires_https_remote():
    assert rehearse_release._base_url("http://127.0.0.1:8000/") == "http://127.0.0.1:8000"
    assert rehearse_release._base_url("http://[::1]:8000") == "http://[::1]:8000"
    with pytest.raises(rehearse_release.SmokeFailure, match="HTTPS"):
        rehearse_release._base_url("http://lab.example.test")


def test_http_client_does_not_follow_redirects():
    handler = rehearse_release._NoRedirectHandler()
    assert handler.redirect_request(None, None, 302, "found", {}, "https://other.test") is None


def test_hosted_smoke_requires_explicit_url_and_auth(tmp_path, monkeypatch):
    for name in ("VAYCA_LAB_URL", "VAYCA_LAB_USERNAME", "VAYCA_LAB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(rehearse_release.SmokeFailure, match="VAYCA_LAB_URL"):
        rehearse_release.hosted_smoke(_artifact(tmp_path))


def test_hosted_smoke_checks_versions_and_uses_mock_only(tmp_path, monkeypatch):
    monkeypatch.setenv("VAYCA_LAB_URL", "https://lab.example.test")
    monkeypatch.setenv("VAYCA_LAB_USERNAME", "operator")
    monkeypatch.setenv("VAYCA_LAB_PASSWORD", "local-secret")
    calls = []
    session_id = "session-1"
    work_id = "work-1"

    def request(method, path, payload):
        calls.append((method, path, payload))
        if path == "/v1/admin/lab/suites":
            return 200, {
                "versions": VERSIONS,
                "suites": [
                    {
                        "suite_id": "traveler-protected",
                        "cases": [
                            {"case_id": case_id}
                            for case_id in rehearse_release._protected_case_ids()
                        ],
                    }
                ],
                "modes": ["mock"],
            }
        if path == "/v1/admin/lab/sessions":
            return 201, {"session_id": session_id, "mode": "mock", "synthetic": True}
        if path == f"/v1/admin/lab/sessions/{session_id}/messages":
            return 202, {"work_id": work_id}
        if path.startswith(f"/v1/admin/lab/jobs/{work_id}"):
            return 200, {
                "status": "completed",
                "response": {"status": "available", "text": "Where are you going?"},
            }
        if path == f"/v1/admin/lab/sessions/{session_id}":
            return 200, {
                "mode": "mock",
                "synthetic": True,
                "transcript": [{"role": "assistant", "text": "Where are you going?"}],
                "runs": [{"model_calls": 0}],
                "daily_model_budget": {"used_usd": "0", "blocked": False},
            }
        raise AssertionError(path)

    result = rehearse_release.hosted_smoke(
        _artifact(tmp_path), requester=request, sleeper=lambda _seconds: None
    )

    assert result["status"] == "passed"
    assert result["hosted_deployment"] == "unverified"
    assert result["rollback"] == "unverified"
    assert calls[0] == ("GET", "/v1/admin/lab/suites", None)
    assert ("POST", "/v1/admin/lab/sessions", {"mode": "mock"}) in calls
    assert (
        "POST",
        f"/v1/admin/lab/sessions/{session_id}/messages",
        {"text": "Plan my trip"},
    ) in calls
    assert all(payload != {"mode": "live"} for _method, _path, payload in calls)


def test_hosted_smoke_stops_before_session_on_version_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("VAYCA_LAB_URL", "https://lab.example.test")
    monkeypatch.setenv("VAYCA_LAB_USERNAME", "operator")
    monkeypatch.setenv("VAYCA_LAB_PASSWORD", "local-secret")

    def request(method, path, _payload):
        assert method == "GET" and path == "/v1/admin/lab/suites"
        return 200, {"versions": {**VERSIONS, "prompt": "old"}}

    with pytest.raises(rehearse_release.SmokeFailure, match="versions.prompt"):
        rehearse_release.hosted_smoke(_artifact(tmp_path), requester=request)
