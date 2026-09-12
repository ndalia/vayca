from types import SimpleNamespace

import pytest

import vayca_agent.services.cloud_run_jobs as cloud_run_jobs
from vayca_agent.services.agent_lab import AgentLab
from vayca_agent.services.cloud_run_jobs import CloudRunJobLauncher, WorkerTriggerError


def test_launcher_is_not_configured_without_a_job_name():
    assert CloudRunJobLauncher.from_settings(SimpleNamespace()) is None


@pytest.mark.asyncio
async def test_launcher_uses_metadata_identity_and_returns_safe_operation(monkeypatch):
    calls = []

    class Response:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            return None

        def json(self):
            return self.body

    class Client:
        def __init__(self, **kwargs):
            calls.append(("client", kwargs))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, **kwargs):
            calls.append(("get", url, kwargs))
            return Response({"access_token": "server-token"})

        async def post(self, url, **kwargs):
            calls.append(("post", url, kwargs))
            return Response({"name": "operations/agent-lab-1", "secret": "not-returned"})

    monkeypatch.setattr(cloud_run_jobs.httpx, "AsyncClient", Client)
    launcher = CloudRunJobLauncher(
        project_id="project",
        region="us-west1",
        job_name="lab-worker",
        token_url="http://metadata/token",
        api_url="https://run.example/v2",
    )

    result = await launcher()

    assert result == {
        "status": "started",
        "job_name": "lab-worker",
        "operation": "operations/agent-lab-1",
    }
    get_call = next(call for call in calls if call[0] == "get")
    post_call = next(call for call in calls if call[0] == "post")
    assert get_call[2]["headers"] == {"Metadata-Flavor": "Google"}
    assert post_call[1] == (
        "https://run.example/v2/projects/project/locations/us-west1/jobs/lab-worker:run"
    )
    assert post_call[2]["headers"] == {"Authorization": "Bearer server-token"}
    assert post_call[2]["json"] == {}


@pytest.mark.asyncio
async def test_agent_lab_reports_trigger_failure_without_exposing_provider_error():
    async def launch():
        raise WorkerTriggerError("private provider detail")

    lab = AgentLab(object(), worker_launcher=launch)
    assert await lab._trigger_worker() == {
        "status": "failed",
        "error_code": "WORKER_TRIGGER_FAILED",
    }
