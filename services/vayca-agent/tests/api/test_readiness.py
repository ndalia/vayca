from types import SimpleNamespace

import httpx
import pytest

from vayca_agent.main import create_app
from vayca_agent.services import readiness


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "database", "storage", "workers"])
async def test_readiness_status_redaction_and_liveness(monkeypatch, tmp_path, failure):
    async def database(*args):
        if failure == "database":
            raise RuntimeError("private-dsn-and-tenant")
        return failure != "workers"

    def storage(*args):
        if failure == "storage":
            raise PermissionError("private-media-path")

    monkeypatch.setattr(readiness, "_database_probe", database)
    monkeypatch.setattr(readiness, "_storage_probe", storage)
    app = create_app(settings=SimpleNamespace(local_storage_path=tmp_path), coordinator=object())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.get("/ready")
        assert result.status_code == (503 if failure else 200)
        assert "private" not in result.text
        assert (await client.get("/health")).status_code == 200


@pytest.mark.asyncio
async def test_unconfigured_database_is_not_ready(tmp_path):
    app = create_app(settings=SimpleNamespace(local_storage_path=tmp_path), coordinator=object())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.get("/ready")
    assert result.status_code == 503
    assert result.json()["checks"] == {
        "database": "unavailable",
        "storage": "ok",
        "workers": "unavailable",
    }
    assert list(tmp_path.iterdir()) == []


def test_storage_probe_preserves_existing_private_files(tmp_path):
    private = tmp_path / "private.txt"
    private.write_bytes(b"preserve me")
    readiness._storage_probe(tmp_path)
    assert list(tmp_path.iterdir()) == [private]
    assert private.read_bytes() == b"preserve me"
    with pytest.raises(OSError):
        readiness._storage_probe(private)


@pytest.mark.asyncio
async def test_slow_database_does_not_hold_probe_open(monkeypatch, tmp_path):
    import asyncio

    async def database(*args):
        await asyncio.sleep(10)

    monkeypatch.setattr(readiness, "_database_probe", database)
    async with asyncio.timeout(3):
        checks = await readiness.check_readiness(
            SimpleNamespace(
                session_factory=object(), settings=SimpleNamespace(local_storage_path=tmp_path)
            )
        )
    assert checks == {"database": "unavailable", "workers": "unavailable", "storage": "ok"}


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_name", ["inbox", "delivery"])
@pytest.mark.parametrize("fails", [False, True])
async def test_worker_records_only_completed_polls(monkeypatch, worker_name, fails):
    import importlib.util
    from pathlib import Path
    from unittest.mock import AsyncMock
    from uuid import uuid4

    path = Path(__file__).parents[2] / f"scripts/run_{worker_name}_worker.py"
    spec = importlib.util.spec_from_file_location("test_worker", path)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    events = []

    async def drain(*args):
        events.append("poll")
        if fails:
            raise RuntimeError("poll failed")
        return {}

    async def record(factory, tenant_id, role):
        events.append(role)

    engine = SimpleNamespace(dispose=AsyncMock())
    container = SimpleNamespace(
        coordinator=object(),
        session_factory=object(),
        channel_registry=object(),
        aclose=AsyncMock(),
    )
    monkeypatch.setattr(worker, "get_settings", lambda: SimpleNamespace(database_url="dummy"))
    poll_module = worker
    if worker_name == "inbox":
        from vayca_agent.services import worker as poll_module
    monkeypatch.setattr(poll_module, "drain_once", drain)
    monkeypatch.setattr(poll_module, "record_poll", record)
    if worker_name == "inbox":
        monkeypatch.setattr(
            "vayca_agent.main._default_container", AsyncMock(return_value=container)
        )
        monkeypatch.setattr(poll_module, "drain_replies", drain)
    else:
        monkeypatch.setattr(worker, "validate_runtime_settings", lambda _: None)
        monkeypatch.setattr(worker, "create_engine", lambda _: engine)
        monkeypatch.setattr(worker, "create_session_factory", lambda _: object())
        monkeypatch.setattr(
            worker, "build_channel_registry", lambda _: SimpleNamespace(names=lambda: [])
        )
    if fails:
        with pytest.raises(RuntimeError, match="poll failed"):
            await worker.run(uuid4(), once=True)
        assert events == ["poll"]
    else:
        await worker.run(uuid4(), once=True)
        assert events == (
            ["poll", "inbox", "poll", "delivery"]
            if worker_name == "inbox"
            else ["poll", "delivery"]
        )
    (container.aclose if worker_name == "inbox" else engine.dispose).assert_awaited_once()
