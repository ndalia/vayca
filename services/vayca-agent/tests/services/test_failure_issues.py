import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

import vayca_agent.services.failure_issues as failure_issues
from vayca_agent.db.models import AgentFailure
from vayca_agent.services.failure_issues import (
    CODEX_IN_PROGRESS_LABEL,
    FailureIssueError,
    GitHubIssueClient,
    GitHubIssueResult,
    build_issue_body,
    issue_marker,
    sync_failure_events,
)


def failure_row(*, fingerprint="f" * 64, code="provider_timeout"):
    now = datetime.now(UTC)
    return AgentFailure(
        id=uuid4(),
        tenant_id=uuid4(),
        fingerprint=fingerprint,
        category="timeout",
        code=code,
        stage="provider",
        operation="places_search",
        provider="google_places",
        retryable=True,
        status_code=408,
        safe_context={"input_shape": "place_search", "http_status": 408},
        occurrence_status="terminal",
        request_id=uuid4(),
        agent_run_id=uuid4(),
        trip_id=uuid4(),
        user_id=uuid4(),
        provenance={"source": "agent_boundary", "redacted": True},
        redaction_status="redacted",
        raw_trace_ref="private://should-not-appear",
        created_at=now,
        updated_at=now,
    )


def test_issue_body_contains_only_bounded_redacted_fields():
    row = failure_row()
    body = build_issue_body([row], lab_base_url="https://lab.example.test")

    assert issue_marker(row.fingerprint) in body
    assert "private://should-not-appear" not in body
    assert "secret" not in body.casefold()
    assert str(row.agent_run_id) in body
    assert "safe trace" in body
    assert len(body) <= 12_000


@pytest.mark.asyncio
async def test_github_issue_creation_uses_labels_and_redacted_body():
    requests = []

    def handler(request):
        requests.append(request)
        if request.method == "GET" and request.url.path.endswith("/labels"):
            return httpx.Response(200, json=[])
        if request.method == "POST" and request.url.path.endswith("/labels"):
            return httpx.Response(201, json={"name": request.url.path})
        if request.method == "GET" and request.url.path.endswith("/search/issues"):
            return httpx.Response(200, json={"items": []})
        if request.method == "POST" and request.url.path.endswith("/issues"):
            return httpx.Response(
                201, json={"number": 17, "html_url": "https://github.test/issues/17"}
            )
        raise AssertionError(f"unexpected GitHub request: {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = GitHubIssueClient(
            "ndalia/vayca",
            "installation-token",
            api_base_url="https://github.test",
            client=http_client,
        )
        result = await client.upsert([failure_row()])

    assert (result.number, result.url) == (17, "https://github.test/issues/17")
    issue_request = next(request for request in requests if request.url.path.endswith("/issues"))
    assert "installation-token" not in issue_request.content.decode()
    assert "private://should-not-appear" not in issue_request.content.decode()


@pytest.mark.asyncio
async def test_existing_issue_is_updated_without_resetting_codex_state():
    row = failure_row()

    def handler(request):
        if request.method == "GET" and request.url.path.endswith("/labels"):
            return httpx.Response(200, json=[{"name": CODEX_IN_PROGRESS_LABEL}])
        if request.method == "POST" and request.url.path.endswith("/labels"):
            return httpx.Response(201, json={"name": request.url.path})
        if request.method == "GET" and request.url.path.endswith("/search/issues"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "number": 23,
                            "html_url": "https://github.test/issues/23",
                            "labels": [{"name": CODEX_IN_PROGRESS_LABEL}],
                        }
                    ]
                },
            )
        if request.method == "PATCH" and request.url.path.endswith("/issues/23"):
            payload = json.loads(request.content)
            assert CODEX_IN_PROGRESS_LABEL in payload["labels"]
            assert "codex:ready" not in payload["labels"]
            return httpx.Response(200, json={"html_url": "https://github.test/issues/23"})
        raise AssertionError(f"unexpected GitHub request: {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = GitHubIssueClient(
            "ndalia/vayca",
            "installation-token",
            api_base_url="https://github.test",
            client=http_client,
        )
        result = await client.upsert([row])

    assert result.number == 23


@pytest.mark.asyncio
async def test_ambiguous_create_reconciles_by_fingerprint():
    calls = {"search": 0}

    def handler(request):
        if request.method == "GET" and request.url.path.endswith("/labels"):
            return httpx.Response(200, json=[])
        if request.method == "POST" and request.url.path.endswith("/labels"):
            return httpx.Response(201, json={"name": "label"})
        if request.method == "GET" and request.url.path.endswith("/search/issues"):
            calls["search"] += 1
            return httpx.Response(
                200,
                json={
                    "items": []
                    if calls["search"] == 1
                    else [{"number": 31, "html_url": "https://github.test/issues/31"}],
                },
            )
        if request.method == "POST" and request.url.path.endswith("/issues"):
            raise httpx.ReadTimeout("response lost")
        raise AssertionError(f"unexpected GitHub request: {request.method} {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = GitHubIssueClient(
            "ndalia/vayca",
            "installation-token",
            api_base_url="https://github.test",
            client=http_client,
        )
        result = await client.upsert([failure_row()])

    assert result.number == 31
    assert calls["search"] == 2


@pytest.mark.asyncio
async def test_outbox_retries_and_duplicate_delivery_reuses_issue(monkeypatch):
    tenant_id = uuid4()
    event_id = uuid4()
    row = failure_row()
    claims = [[(tenant_id, event_id)], [(tenant_id, event_id)], []]
    finished = []

    async def claim(_session_factory, _limit):
        return claims.pop(0)

    async def event_rows(_session_factory, _tenant_id, _event_id):
        return object(), [row]

    async def finish(_session_factory, _tenant_id, _event_id, rows, result, error_code):
        finished.append((rows, result, error_code))

    monkeypatch.setattr(failure_issues, "_claim_events", claim)
    monkeypatch.setattr(failure_issues, "_event_rows", event_rows)
    monkeypatch.setattr(failure_issues, "_finish_event", finish)

    class Client:
        def __init__(self):
            self.calls = 0

        async def upsert(self, rows, *, lab_base_url=None):
            self.calls += 1
            if self.calls == 1:
                raise FailureIssueError("github_timeout")
            return GitHubIssueResult(17, "https://github.test/issues/17")

    client = Client()
    settings = SimpleNamespace(
        failure_issue_sync_enabled=True,
        failure_issue_sync_dry_run=False,
        failure_issue_sync_batch_size=1,
        agent_lab_base_url="https://lab.test",
    )

    first = await sync_failure_events(object(), settings, client=client)
    second = await sync_failure_events(object(), settings, client=client)
    third = await sync_failure_events(object(), settings, client=client)

    assert (first.claimed, first.failed) == (1, 1)
    assert (second.claimed, second.processed) == (1, 1)
    assert third.claimed == 0
    assert finished[0][2] == "github_timeout"
    assert finished[1][1].number == 17


@pytest.mark.asyncio
async def test_enabled_sync_without_installation_token_is_safe_failure():
    settings = SimpleNamespace(
        failure_issue_sync_enabled=True,
        failure_issue_sync_dry_run=False,
        failure_issue_sync_batch_size=1,
        failure_github_installation_token=None,
    )

    summary = await sync_failure_events(object(), settings)

    assert (summary.claimed, summary.processed, summary.failed) == (0, 0, 1)
