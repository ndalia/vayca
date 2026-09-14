from vayca_agent.services import lab_evidence


def test_release_versions_fails_closed_for_shallow_container_module(monkeypatch):
    monkeypatch.setattr(lab_evidence, "__file__", "/app/src/vayca_agent/services/lab_evidence.py")

    def missing_git(*_args, **_kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(lab_evidence.subprocess, "run", missing_git)

    versions = lab_evidence.release_versions()

    assert versions["commit"] == "unverified"
    assert versions["immutable"] is False
    assert versions["schema_expected"] is None
