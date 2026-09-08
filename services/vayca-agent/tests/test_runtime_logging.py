"""Verify emitted process output with synthetic private data, never live credentials."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[1]


def _env():
    return {"PATH": os.defpath, "PYTHONPATH": str(SERVICE / "src"), "APP_ENV": "test"}


def test_structured_logs_hide_library_urls_payloads_and_exception_text(tmp_path):
    code = """
import asyncio, logging, logging.config
from types import SimpleNamespace
from uuid import UUID
import httpx, uvicorn
from vayca_agent.logging import configure_logging, get_logger, log_request
from vayca_agent.main import create_app

logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)
configure_logging("DEBUG")
tenant = "11111111-1111-1111-1111-111111111111"
log_request(get_logger(), "provider_request", provider="weatherapi", operation="get_weather",
    status_code=200, latency_ms=12, success=True, tenant_id=tenant,
    message="CANARY_PRIVATE", token="CANARY_PRIVATE", url="CANARY_PRIVATE")
log_request(get_logger(), "worker_poll", role="inbox", tenant_id="CANARY_PRIVATE",
    outcomes={"completed": 1, "CANARY_PRIVATE": 2, "failed": "CANARY_PRIVATE"})
logging.getLogger("httpx").warning("https://provider.test/?key=CANARY_PRIVATE")
logging.getLogger("uvicorn.access").info("/itinerary/CANARY_PRIVATE?token=CANARY_PRIVATE")
try:
    raise ValueError("CANARY_PRIVATE connection password")
except ValueError:
    logging.getLogger("uvicorn.error").exception("CANARY_PRIVATE")

app = create_app(settings=SimpleNamespace(app_env="test"), coordinator=object())
@app.get("/test_failure")
async def test_failure():
    raise RuntimeError("CANARY_PRIVATE")

async def check():
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.get("/health?key=CANARY_PRIVATE",
            headers={"x-request-id":"CANARY_PRIVATE"})
        UUID(first.headers["x-request-id"])
        second = await client.get("/health", headers={"x-request-id":tenant})
        assert second.headers["x-request-id"] == tenant
        assert (await client.get("/CANARY_PRIVATE?secret=CANARY_PRIVATE")).status_code == 404
        assert (await client.get("/test_failure")).status_code == 500
asyncio.run(check())
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=_env(), capture_output=True, timeout=15
    )
    assert result.returncode == 0, result.stderr.decode()
    assert b"CANARY_PRIVATE" not in result.stdout + result.stderr
    rows = [json.loads(line) for line in result.stderr.splitlines()]
    provider = next(row for row in rows if row["event"] == "provider_request")
    assert provider["provider"] == "weatherapi" and provider["latency_ms"] == 12
    assert provider["success"] is True and provider["tenant_id"].startswith("11111111")
    worker = next(row for row in rows if row["event"] == "worker_poll")
    assert worker["outcomes"] == {"completed": 1} and "tenant_id" not in worker
    requests = [row for row in rows if row["event"] == "http_request"]
    assert [(row["route"], row["status_code"]) for row in requests] == [
        ("health", 200),
        ("health", 200),
        ("unmatched", 404),
        ("test_failure", 500),
    ]
    assert any(row.get("error_type") == "ValueError" for row in rows)
    assert all("at" in row and "level" in row for row in rows)


@pytest.mark.parametrize(
    "script",
    ["run_api", "run_inbox_worker", "run_delivery_worker", "run_monitor_worker", "run_migrations"],
)
def test_startup_settings_failure_is_redacted_and_nonzero(tmp_path, script):
    env = {**_env(), "APP_ENV": "CANARY_PRIVATE", "DATABASE_URL": "CANARY_PRIVATE"}
    args = [sys.executable, str(SERVICE / f"scripts/{script}.py")]
    if script in {"run_inbox_worker", "run_delivery_worker"}:
        args += ["--tenant-id", "11111111-1111-1111-1111-111111111111", "--once"]
    result = subprocess.run(args, cwd=tmp_path, env=env, capture_output=True, timeout=15)
    assert result.returncode == 1
    assert b"CANARY_PRIVATE" not in result.stdout + result.stderr
    rows = [json.loads(line) for line in result.stderr.splitlines()]
    assert rows[-1]["event"] == "process_failed"
    assert rows[-1]["error_type"] == "ValidationError"


def test_migration_failure_redacts_alembic_exception(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SERVICE / "scripts/run_migrations.py")],
        cwd=tmp_path,
        env={**_env(), "DATABASE_URL": "CANARY_PRIVATE"},
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 1
    assert b"CANARY_PRIVATE" not in result.stdout + result.stderr
    rows = [json.loads(line) for line in result.stderr.splitlines()]
    assert rows[-1]["event"] == "process_failed"
    assert rows[-1]["error_type"] == "ArgumentError"
    assert not any(row["event"] == "migration_completed" for row in rows)


@pytest.mark.parametrize("started", [True, False])
def test_api_launcher_keeps_safe_logging_and_reports_startup_result(tmp_path, started):
    code = f"""
import runpy, uvicorn
from types import SimpleNamespace
import vayca_agent.config
vayca_agent.config.get_settings = lambda: SimpleNamespace(host="127.0.0.1", port=8000)
class Server:
    def __init__(self, config):
        assert config.log_config is None and not config.access_log
        assert config.app == "vayca_agent.main:app"
        assert config.host == "127.0.0.1" and config.port == 8000
        self.started = False
    async def serve(self):
        self.started = {started}
uvicorn.Server = Server
runpy.run_path({str(SERVICE / "scripts/run_api.py")!r}, run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=_env(), capture_output=True, timeout=15
    )
    assert result.returncode == (0 if started else 1), result.stderr.decode()
    if not started:
        assert json.loads(result.stderr.splitlines()[-1])["event"] == "process_failed"


def test_migration_wrapper_only_reports_completion_after_upgrade_returns(tmp_path):
    code = f"""
import runpy
from alembic import command
def upgrade(config, revision):
    assert revision == "head"
    assert config.get_main_option("script_location").endswith("/migrations")
command.upgrade = upgrade
runpy.run_path({str(SERVICE / "scripts/run_migrations.py")!r}, run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=_env(), capture_output=True, timeout=15
    )
    assert result.returncode == 0, result.stderr.decode()
    assert [json.loads(line)["event"] for line in result.stderr.splitlines()] == [
        "migration_started",
        "migration_completed",
    ]


def test_migration_env_preserves_cloud_sql_socket_url(monkeypatch):
    import runpy
    from contextlib import nullcontext

    from alembic import context

    captured = {}

    class Config:
        config_ini_section = "alembic"

        def get_main_option(self, name):
            return "postgresql+psycopg://user:password@/vayca"

    monkeypatch.setattr(context, "config", Config(), raising=False)
    monkeypatch.setattr(context, "is_offline_mode", lambda: True)
    monkeypatch.setattr(context, "configure", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr(context, "begin_transaction", lambda: nullcontext())
    monkeypatch.setattr(context, "run_migrations", lambda: None)
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+psycopg://user:password@/vayca?host=%2Fcloudsql%2Fproject%3Aus-west1%3Avayca-db",
    )

    runpy.run_path(str(SERVICE / "migrations/env.py"), run_name="migrations.env")

    assert captured["url"].endswith("?host=%2Fcloudsql%2Fproject%3Aus-west1%3Avayca-db")
