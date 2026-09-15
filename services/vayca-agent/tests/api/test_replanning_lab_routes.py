import httpx
import pytest

from vayca_agent.config import Settings
from vayca_agent.main import create_app


@pytest.mark.asyncio
async def test_replanning_surface_is_private_and_runs_the_lab():
    settings = Settings(
        _env_file=None,
        app_env="test",
        admin_username="operator",
        admin_password="secret",
        agent_lab_enabled=True,
    )
    app = create_app(settings=settings, coordinator=object())
    auth = ("operator", "secret")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/admin/lab/replanning")).status_code == 401

        page = await client.get("/admin/lab/replanning", auth=auth)
        assert page.status_code == 200
        assert "Travel replanning, made visible" in page.text
        assert 'class="lab-app replanning-app"' in page.text
        assert 'class="lab-brand-logo"' in page.text
        assert "replanning-brandmark" not in page.text
        assert "DEMO · FIXTURES ONLY" in page.text
        assert 'id="lab-sidebar"' in page.text

        scenarios = await client.get("/v1/admin/lab/replanning/scenarios?seed=7&count=3", auth=auth)
        assert scenarios.status_code == 200
        scenario_payload = scenarios.json()
        assert scenario_payload["reference"]["case_id"] == "delayed_arrival_001"
        assert "expectations" not in scenarios.text

        real_without_confirmation = await client.post(
            "/v1/admin/lab/replanning/run",
            auth=auth,
            json={"case_id": "delayed_arrival_001", "mode": "real", "model": "ollama:test"},
        )
        assert real_without_confirmation.status_code == 400

        run = await client.post(
            "/v1/admin/lab/replanning/run",
            auth=auth,
            json={"case_id": "delayed_arrival_001", "mode": "offline"},
        )
        assert run.status_code == 201
        payload = run.json()
        assert payload["run"]["harness_completed"] is True
        assert "report.md" in payload["artifact_names"]
        assert any(event["kind"] == "mcp.discovery" for event in payload["trace"])
        assert any(event["kind"] == "tool.call" for event in payload["trace"])

        artifact = await client.get(
            f"/v1/admin/lab/replanning/artifacts/{payload['run']['run_id']}/report.md",
            auth=auth,
        )
        assert artifact.status_code == 200
        assert "# VAYCA Lab run" in artifact.text
