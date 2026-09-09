import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.main import create_app


@pytest.mark.asyncio
async def test_public_boundary_and_embedded_worker_lifecycle(monkeypatch):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def poll(container, tenant):
        assert tenant == settings.whatsapp_tenant_id
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr("vayca_agent.services.worker.poll", poll)
    settings = SimpleNamespace(
        public_channel_only=True, embedded_inbox_worker=True, whatsapp_tenant_id=uuid4()
    )
    app = create_app(settings=settings, coordinator=object())
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(started.wait(), 1)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/health")).status_code == 200
            home = await client.get("/")
            assert home.status_code == 200
            assert "VAYCA" in home.text
            assert "withvayca@gmail.com" in home.text
            assert "Helpful enough to act." in home.text
            assert "Careful enough to ask." in home.text
            assert "HIGH RISK" in home.text
            assert "ON TRACK" in home.text
            for detail in ("whatsapp", "reservation", "evidence", "disruption", "flight"):
                assert detail not in home.text.lower()
            for path in ("/styles.css", "/script.js", "/assets/hero-train.jpg"):
                assert (await client.get(path)).status_code == 200
            for path in ("/docs", "/openapi.json", "/ready", "/v1/trips", "/itinerary/api/admin"):
                assert (await client.get(path)).status_code == 404
            assert (await client.get("/itinerary")).status_code == 200
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_stopped_worker_fails_liveness(monkeypatch):
    monkeypatch.setattr("vayca_agent.services.worker.poll", AsyncMock())
    app = create_app(
        settings=SimpleNamespace(embedded_inbox_worker=True, whatsapp_tenant_id=uuid4()),
        coordinator=object(),
    )
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/health")).status_code == 503


@pytest.mark.asyncio
async def test_request_throttle_rejects_overlapping_work():
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowCoordinator:
        async def process_message(
            self, envelope: IncomingEnvelope, *, thread_id: str
        ) -> dict[str, str]:
            del envelope, thread_id
            started.set()
            await release.wait()
            return {"status": "completed", "response_text": "ok"}

    settings = SimpleNamespace(
        app_env="test",
        internal_api_key="internal-secret",
        request_max_in_flight=1,
    )
    app = create_app(settings=settings, coordinator=SlowCoordinator())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        first = asyncio.create_task(
            client.post(
                "/v1/messages",
                headers={"X-Internal-API-Key": "internal-secret"},
                json={"text": "first"},
            )
        )
        await asyncio.wait_for(started.wait(), 1)
        second = await client.post(
            "/v1/messages",
            headers={"X-Internal-API-Key": "internal-secret"},
            json={"text": "second"},
        )
        release.set()
        first_response = await first

    assert second.status_code == 429
    assert second.headers["retry-after"] == "1"
    assert first_response.status_code == 200
