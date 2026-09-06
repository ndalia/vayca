"""Flight monitoring needs only its tenant, database and selected flight provider."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from vayca_agent.config import Settings
from vayca_agent.providers import registry as providers


def settings(**values):
    return Settings(
        _env_file=None,
        **{
            "app_env": "production",
            "database_url": "postgresql://dummy:dummy@localhost/test",
            "flight_provider": "aerodatabox",
            "aerodatabox_api_key": "dummy-flight",
            "weather_provider": "weatherapi",
            "weatherapi_api_key": None,
            "internal_api_key": None,
            "openai_api_key": None,
            **values,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["aerodatabox", "airlabs", "flightaware"])
async def test_flight_registry_has_no_unrelated_dependencies(monkeypatch, provider):
    def forbidden(*args, **kwargs):
        raise AssertionError("The flight monitor must not construct weather or storage")

    for name in ("WeatherAPIProvider", "OpenMeteoWeatherProvider", "LocalFilesystemStorage"):
        monkeypatch.setattr(providers, name, forbidden)
    registry = providers.build_flight_registry(
        settings(flight_provider=provider, **{f"{provider}_api_key": "dummy-flight"})
    )
    assert set(registry.names()) == {f"flight:{provider}", "flight:default"}
    assert registry.flight.name == provider
    assert registry.get("weather") is None and registry.get("storage") is None
    await registry.flight.aclose()


@pytest.mark.parametrize("provider", ["aerodatabox", "airlabs", "flightaware"])
@pytest.mark.parametrize("key", [None, "   "])
def test_flight_registry_still_requires_its_key(provider, key):
    with pytest.raises(ValueError):
        providers.build_flight_registry(
            settings(flight_provider=provider, **{f"{provider}_api_key": key})
        )


def test_production_monitor_never_falls_back_to_fake():
    with pytest.raises(ValueError, match="Fake flight"):
        providers.build_flight_registry(settings(flight_provider="fake"))


def _script():
    path = Path(__file__).parents[1] / "scripts/run_monitor_worker.py"
    spec = importlib.util.spec_from_file_location("monitor_entrypoint", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "engine", "poll", "dispose"])
async def test_monitor_entrypoint_closes_only_owned_resources(monkeypatch, failure):
    worker = _script()
    tenant = UUID("11111111-1111-1111-1111-111111111111")
    monkeypatch.setenv("MONITOR_TENANT_ID", str(tenant))
    monkeypatch.setenv("MONITOR_POLL_INTERVAL_SECONDS", "30")
    monkeypatch.setattr(worker, "get_settings", settings)
    flight = SimpleNamespace(name="aerodatabox", aclose=AsyncMock())
    registry = providers.ProviderRegistry({"flight:default": flight})
    monkeypatch.setattr(worker, "build_flight_registry", lambda _: registry)
    engine = SimpleNamespace(
        dispose=AsyncMock(side_effect=RuntimeError("dispose") if failure == "dispose" else None)
    )

    def create(_):
        if failure == "engine":
            raise RuntimeError("engine")
        return engine

    monkeypatch.setattr(worker, "create_engine", create)
    monkeypatch.setattr(worker, "create_session_factory", lambda _: object())
    poll = AsyncMock(
        return_value=[], side_effect=RuntimeError("poll") if failure == "poll" else None
    )
    monkeypatch.setattr(
        worker,
        "MonitorWorker",
        lambda *args, **kwargs: SimpleNamespace(
            poll_once=poll, poll_interval_seconds=kwargs["poll_interval_seconds"]
        ),
    )
    if failure:
        with pytest.raises(RuntimeError, match=failure):
            await worker._run(True)
    else:
        await worker._run(True)
    flight.aclose.assert_awaited_once()
    if failure != "engine":
        engine.dispose.assert_awaited_once()
        poll.assert_awaited_once_with(tenant)


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant", ["", "invalid"])
async def test_invalid_monitor_tenant_precedes_resource_creation(monkeypatch, tenant):
    worker = _script()
    monkeypatch.setenv("MONITOR_TENANT_ID", tenant)
    monkeypatch.setattr(worker, "get_settings", settings)

    def forbidden(_):
        raise AssertionError("No provider or engine should be constructed")

    monkeypatch.setattr(worker, "build_flight_registry", forbidden)
    monkeypatch.setattr(worker, "create_engine", forbidden)
    with pytest.raises(SystemExit, match="MONITOR_TENANT_ID"):
        await worker._run(True)


def test_current_monitor_starts_from_its_mounted_secrets_without_weather_authority(tmp_path):
    service = Path(__file__).resolve().parents[1]
    (tmp_path / "database-url").write_text("postgresql://dummy:dummy@127.0.0.1:1/test")
    (tmp_path / "aerodatabox-api-key").write_text("dummy-flight")
    code = f"""
import os, runpy, sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
import httpx
from sqlalchemy.ext.asyncio import AsyncEngine
import vayca_agent.workers.monitor

httpx.AsyncClient.request = AsyncMock(side_effect=AssertionError("No provider request allowed"))
AsyncEngine.connect = lambda _: (_ for _ in ()).throw(AssertionError("No DB connection allowed"))
async def poll(tenant):
    assert str(tenant) == "11111111-1111-1111-1111-111111111111"
    return []
def worker(factory, registry, **kwargs):
    assert set(registry.names()) == {{"flight:aerodatabox", "flight:default"}}
    assert not any(os.environ.get(key) for key in (
        "WEATHERAPI_API_KEY", "INTERNAL_API_KEY", "OPENAI_API_KEY", "WHATSAPP_ACCESS_TOKEN"))
    return SimpleNamespace(poll_once=poll, poll_interval_seconds=30)
vayca_agent.workers.monitor.MonitorWorker = worker
sys.argv = ["monitor", "--once"]
runpy.run_path({str(service / "scripts/run_monitor_worker.py")!r}, run_name="__main__")
"""
    result = subprocess.run(
        [str(service / "docker/entrypoint.sh"), sys.executable, "-c", code],
        cwd=tmp_path,
        capture_output=True,
        timeout=10,
        env={
            "PATH": os.defpath,
            "PYTHONPATH": str(service / "src"),
            "VAYCA_SECRET_DIR": str(tmp_path),
            "APP_ENV": "production",
            "FLIGHT_PROVIDER": "aerodatabox",
            "WEATHER_PROVIDER": "weatherapi",
            "MONITOR_TENANT_ID": "11111111-1111-1111-1111-111111111111",
        },
    )
    assert result.returncode == 0, result.stderr.decode()
    assert b"dummy-flight" not in result.stdout + result.stderr
    assert b"dummy:dummy" not in result.stdout + result.stderr
