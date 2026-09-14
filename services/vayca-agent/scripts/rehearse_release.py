"""Run local release checks or an explicitly requested private-lab smoke."""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVICE_ROOT.parents[1]
DEFAULT_ARTIFACT = SERVICE_ROOT / "dist" / "release-version.json"
VERSION_KEYS = ("commit", "prompt", "rubric", "policy", "schema_expected")


class SmokeFailure(RuntimeError):
    """A hosted smoke could not prove the requested release contract."""

    def __init__(self, phase: str, message: str) -> None:
        super().__init__(message)
        self.phase = phase


JsonRequester = Callable[[str, str, Mapping[str, Any] | None], tuple[int, Any]]


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_URL_OPENER = build_opener(_NoRedirectHandler)


def _versions() -> dict[str, Any]:
    """Read the canonical Lab version evidence without duplicating its hash logic."""

    for path in (SERVICE_ROOT / "src", SERVICE_ROOT):
        value = str(path)
        if value not in sys.path:
            sys.path.insert(0, value)
    from vayca_agent.services.lab_evidence import release_versions

    return dict(release_versions())


def _service_version() -> str:
    import tomllib

    with (SERVICE_ROOT / "pyproject.toml").open("rb") as stream:
        return str(tomllib.load(stream)["project"]["version"])


def _protected_case_ids() -> list[str]:
    values = json.loads((SERVICE_ROOT / "evals" / "traveler_golden.json").read_text())
    if not isinstance(values, list):
        raise ValueError("traveler golden set must be a list")
    return [str(value["case_id"]) for value in values if isinstance(value, dict)]


def _is_commit(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 40
        and value == value.lower()
        and all(character in "0123456789abcdef" for character in value)
    )


def _artifact_payload(
    check_mode: str,
    exit_code: int,
    versions_before: Mapping[str, Any],
    versions_after: Mapping[str, Any],
) -> dict[str, Any]:
    before = dict(versions_before)
    after = dict(versions_after)
    unchanged = before == after
    version_contract_present = all(
        isinstance(after.get(key), str) and bool(after[key]) for key in VERSION_KEYS
    )
    eligible = (
        check_mode == "all"
        and exit_code == 0
        and unchanged
        and version_contract_present
        and before.get("immutable") is True
        and after.get("immutable") is True
        and _is_commit(after.get("commit"))
    )
    return {
        "format": "vayca-release-v1",
        "service": "vayca-agent",
        "version": _service_version(),
        "versions": after,
        "version_check": {
            "unchanged": unchanged,
            "immutable_before": before.get("immutable") is True,
            "immutable_after": after.get("immutable") is True,
            "before": before,
            "after": after,
        },
        "protected_traveler": {
            "suite_id": "traveler-protected",
            "case_ids": _protected_case_ids(),
            "mode": "mock",
            "model_calls": 0,
            "delivery": "private-api",
        },
        "checks": {
            "command": f"sh tools/check-ci.sh {check_mode}",
            "mode": check_mode,
            "status": "passed" if exit_code == 0 else "not_passed",
            "exit_code": exit_code,
        },
        "release_eligible": eligible,
        "hosted_deployment": "unverified",
        "rollback": "unverified",
    }


def _write_artifact(path: Path, payload: Mapping[str, Any]) -> None:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as stream:
        temporary = Path(stream.name)
        stream.write(content)
    temporary.replace(path)


def _run_checks(check_mode: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["sh", "tools/check-ci.sh", check_mode], cwd=REPO_ROOT, check=False)


def local_rehearsal(*, check_mode: str, artifact_path: Path) -> tuple[dict[str, Any], int]:
    versions_before = _versions()
    try:
        result = _run_checks(check_mode)
        exit_code = result.returncode
    except OSError:
        exit_code = 127
    versions_after = _versions()
    payload = _artifact_payload(check_mode, exit_code, versions_before, versions_after)
    _write_artifact(artifact_path, payload)
    return payload, 0 if payload["release_eligible"] else 1


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SmokeFailure("configuration", f"{name} must be set explicitly")
    return value


def _base_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise SmokeFailure("configuration", "VAYCA_LAB_URL is malformed") from None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SmokeFailure("configuration", "VAYCA_LAB_URL must be an absolute HTTP(S) URL")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise SmokeFailure("configuration", "VAYCA_LAB_URL must not contain credentials or a query")
    hostname = (parsed.hostname or "").casefold().rstrip(".")
    if parsed.scheme == "http" and hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise SmokeFailure(
            "configuration", "VAYCA_LAB_URL must use HTTPS; HTTP is allowed only for loopback"
        )
    return value.rstrip("/")


def _request_json(
    base_url: str,
    auth_header: str,
    method: str,
    path: str,
    payload: Mapping[str, Any] | None,
    timeout: float,
) -> tuple[int, Any]:
    request = Request(
        f"{base_url}{path}",
        data=None if payload is None else json.dumps(payload).encode(),
        headers={
            "Accept": "application/json",
            "Authorization": auth_header,
            **({"Content-Type": "application/json"} if payload is not None else {}),
        },
        method=method,
    )
    try:
        with _URL_OPENER.open(request, timeout=timeout) as response:
            return int(response.status), json.loads(response.read())
    except HTTPError as exc:
        raise SmokeFailure("http", f"{method} {path} returned HTTP {exc.code}") from None
    except (OSError, URLError, TimeoutError, ValueError) as exc:
        raise SmokeFailure(
            "http", f"{method} {path} was unavailable: {type(exc).__name__}"
        ) from None


def _call(
    requester: JsonRequester,
    method: str,
    path: str,
    payload: Mapping[str, Any] | None,
    expected_status: int,
    phase: str,
) -> dict[str, Any]:
    status, body = requester(method, path, payload)
    if status != expected_status:
        raise SmokeFailure(
            phase, f"{method} {path} returned HTTP {status}, expected {expected_status}"
        )
    if not isinstance(body, Mapping):
        raise SmokeFailure(phase, f"{method} {path} did not return a JSON object")
    return dict(body)


def _load_release_artifact(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.expanduser().read_text())
    except (OSError, ValueError) as exc:
        raise SmokeFailure(
            "artifact", f"release artifact could not be read: {type(exc).__name__}"
        ) from None
    if not isinstance(value, dict) or value.get("format") != "vayca-release-v1":
        raise SmokeFailure("artifact", "release artifact format is unsupported")
    if value.get("service") != "vayca-agent" or value.get("release_eligible") is not True:
        raise SmokeFailure("artifact", "release artifact is not an eligible immutable rehearsal")
    versions = value.get("versions")
    if not isinstance(versions, Mapping) or versions.get("immutable") is not True:
        raise SmokeFailure("artifact", "release artifact lacks immutable Lab versions")
    version_check = value.get("version_check")
    if (
        not isinstance(version_check, Mapping)
        or version_check.get("unchanged") is not True
        or version_check.get("immutable_before") is not True
        or version_check.get("immutable_after") is not True
        or version_check.get("before") != version_check.get("after")
        or version_check.get("after") != dict(versions)
    ):
        raise SmokeFailure(
            "artifact", "release artifact lacks an unchanged immutable version check"
        )
    for key in VERSION_KEYS:
        if not isinstance(versions.get(key), str) or not versions[key]:
            raise SmokeFailure("artifact", f"release artifact is missing versions.{key}")
    if not _is_commit(versions.get("commit")):
        raise SmokeFailure("artifact", "release artifact has an invalid commit version")
    protected = value.get("protected_traveler")
    if (
        not isinstance(protected, Mapping)
        or protected.get("suite_id") != "traveler-protected"
        or not isinstance(protected.get("case_ids"), list)
        or not all(isinstance(case_id, str) and case_id for case_id in protected["case_ids"])
    ):
        raise SmokeFailure("artifact", "release artifact lacks the protected traveler case set")
    return value


def hosted_smoke(
    artifact_path: Path,
    *,
    timeout_seconds: float = 60.0,
    requester: JsonRequester | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    artifact = _load_release_artifact(artifact_path)
    base_url = _base_url(_required_env("VAYCA_LAB_URL"))
    username = _required_env("VAYCA_LAB_USERNAME")
    password = _required_env("VAYCA_LAB_PASSWORD")
    auth_header = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
    if timeout_seconds <= 0:
        raise SmokeFailure("configuration", "timeout must be positive")
    if requester is None:

        def requester(method: str, path: str, payload: Mapping[str, Any] | None):
            return _request_json(
                base_url, auth_header, method, path, payload, min(timeout_seconds, 10.0)
            )

    suites = _call(requester, "GET", "/v1/admin/lab/suites", None, 200, "version")
    expected_versions = artifact["versions"]
    actual_versions = suites.get("versions")
    if not isinstance(actual_versions, Mapping):
        raise SmokeFailure("version", "Lab suites response has no versions object")
    for key in VERSION_KEYS:
        if actual_versions.get(key) != expected_versions[key]:
            raise SmokeFailure("version", f"Lab versions.{key} does not match the artifact")
    if actual_versions.get("immutable") is not True:
        raise SmokeFailure("version", "hosted Lab did not report immutable version evidence")

    protected = next(
        (
            suite
            for suite in suites.get("suites", [])
            if isinstance(suite, Mapping) and suite.get("suite_id") == "traveler-protected"
        ),
        None,
    )
    expected_cases = artifact["protected_traveler"]["case_ids"]
    actual_cases = (
        [
            str(case.get("case_id"))
            for case in protected["cases"]
            if isinstance(case, Mapping) and case.get("case_id")
        ]
        if isinstance(protected, Mapping) and isinstance(protected.get("cases"), list)
        else []
    )
    if (
        protected is None
        or set(actual_cases) != set(expected_cases)
        or len(actual_cases) != len(expected_cases)
    ):
        raise SmokeFailure("suite", "hosted protected traveler suite does not match the artifact")
    if not isinstance(suites.get("modes"), list) or "mock" not in suites["modes"]:
        raise SmokeFailure("suite", "hosted Lab does not advertise mock mode")

    session = _call(
        requester,
        "POST",
        "/v1/admin/lab/sessions",
        {"mode": "mock"},
        201,
        "session",
    )
    session_id = str(session.get("session_id") or "")
    if session.get("mode") != "mock" or session.get("synthetic") is not True or not session_id:
        raise SmokeFailure("session", "hosted Lab did not create a synthetic mock session")

    accepted = _call(
        requester,
        "POST",
        f"/v1/admin/lab/sessions/{quote(session_id, safe='')}/messages",
        {"text": "Plan my trip"},
        202,
        "message",
    )
    work_id = str(accepted.get("work_id") or "")
    if not work_id:
        raise SmokeFailure("message", "hosted Lab did not return a worker work_id")
    job_path = (
        f"/v1/admin/lab/jobs/{quote(work_id, safe='')}?{urlencode({'session_id': session_id})}"
    )
    deadline = time.monotonic() + timeout_seconds
    while True:
        job = _call(requester, "GET", job_path, None, 200, "worker")
        job_status = str(job.get("status") or "")
        if job_status == "completed":
            break
        if job_status in {"failed", "review", "awaiting_approval"}:
            raise SmokeFailure("worker", f"hosted Lab worker ended with {job_status}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SmokeFailure("worker", "hosted Lab worker did not complete before timeout")
        sleeper(min(1.0, remaining))

    response = job.get("response")
    if not isinstance(response, Mapping) or response.get("status") != "available":
        raise SmokeFailure("worker", "hosted Lab worker completed without a private response")

    view = _call(
        requester,
        "GET",
        f"/v1/admin/lab/sessions/{quote(session_id, safe='')}",
        None,
        200,
        "transcript",
    )
    runs = view.get("runs")
    transcript = view.get("transcript")
    if view.get("mode") != "mock" or view.get("synthetic") is not True:
        raise SmokeFailure("transcript", "hosted Lab session is not synthetic mock mode")
    if (
        not isinstance(runs, list)
        or not runs
        or any(not isinstance(run, Mapping) or run.get("model_calls") != 0 for run in runs)
    ):
        raise SmokeFailure("transcript", "hosted mock journey made a model call")
    if not isinstance(transcript, list) or not any(
        isinstance(message, Mapping)
        and message.get("role") == "assistant"
        and str(message.get("text") or "").strip()
        for message in transcript
    ):
        raise SmokeFailure("transcript", "hosted mock journey produced no assistant response")
    budget = view.get("daily_model_budget")
    if isinstance(budget, Mapping):
        try:
            used = Decimal(str(budget.get("used_usd", "0")))
        except (InvalidOperation, ValueError):
            raise SmokeFailure("transcript", "hosted model budget was not numeric") from None
        if used != 0:
            raise SmokeFailure("transcript", "hosted mock journey recorded model spend")

    return {
        "status": "passed",
        "hosted_smoke": "passed",
        "hosted_deployment": "unverified",
        "rollback": "unverified",
        "service": artifact["service"],
        "versions": dict(actual_versions),
        "session_id": session_id,
        "work_id": work_id,
        "model_calls": 0,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--hosted-smoke",
        action="store_true",
        help="call the explicitly configured private Lab; never deploy or roll back",
    )
    parser.add_argument("--artifact", type=Path, default=DEFAULT_ARTIFACT)
    parser.add_argument("--check-mode", choices=("workspace", "agent", "all"), default="all")
    parser.add_argument("--timeout", type=float, default=60.0)
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.hosted_smoke:
        try:
            result = hosted_smoke(args.artifact, timeout_seconds=args.timeout)
        except SmokeFailure as exc:
            result = {
                "status": "unverified",
                "hosted_smoke": "unverified",
                "hosted_deployment": "unverified",
                "rollback": "unverified",
                "phase": exc.phase,
                "error": str(exc),
            }
            print(json.dumps(result, indent=2, sort_keys=True))
            return 1
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    result, exit_code = local_rehearsal(check_mode=args.check_mode, artifact_path=args.artifact)
    print(json.dumps(result, indent=2, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
