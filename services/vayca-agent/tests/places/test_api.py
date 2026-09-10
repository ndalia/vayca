import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from tests.api.test_main import FakeCoordinator

from vayca_agent.config import Settings
from vayca_agent.main import create_app
from vayca_agent.places.request import DayRequest


class _Uow:
    repository = object()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return None


class _Coordinator:
    def _unit_of_work(self):
        return _Uow()


@pytest.mark.asyncio
async def test_places_boundary_does_not_trust_identity_headers():
    app = create_app(settings=Settings(app_env="test"), coordinator=FakeCoordinator())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/itinerary/api/places/interactions",
                headers={"X-Tenant-ID": str(uuid4()), "X-User-ID": str(uuid4())},
                json={"idempotency_key": "fake", "place_id": str(uuid4()), "event_type": "visited"},
            )
            assert response.status_code == 401
            assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_day_uses_hot_places_when_corpus_config_is_unavailable(monkeypatch, tmp_path):
    from vayca_agent.api import places as places_api

    tenant_id, user_id, trip_id = uuid4(), uuid4(), uuid4()
    coordinator = _Coordinator()
    auth = (coordinator, (tenant_id, user_id, trip_id), "token")
    manifest_path = tmp_path / "missing-corpus.json"
    settings = Settings(app_env="test", places_corpus_manifest=str(manifest_path))
    active = SimpleNamespace(settings=settings)
    data = DayRequest(
        day=date(2026, 9, 10),
        start_at=datetime(2026, 9, 10, 9, tzinfo=UTC),
        end_at=datetime(2026, 9, 10, 17, tzinfo=UTC),
        timezone="UTC",
        latitude=37.78,
        longitude=-122.42,
        budget={"currency": "USD", "hard_limit": "50"},
    )
    seen = {}

    async def fake_scope(repository, token):
        return tenant_id, user_id, trip_id

    async def fake_generate_day(repository, tenant, user, trip, request, **kwargs):
        seen["scope"] = (tenant, user, trip)
        seen["corpus"] = kwargs["corpus"]
        return {"telemetry": {"warnings": []}, "hot_candidates": True}

    monkeypatch.setattr(places_api, "grant_scope", fake_scope)
    monkeypatch.setattr("vayca_agent.places.engine.generate_day", fake_generate_day)

    response = await places_api.day(data, auth=auth, active=active)
    payload = json.loads(response.body)

    assert seen == {"scope": (tenant_id, user_id, trip_id), "corpus": None}
    assert payload["hot_candidates"] is True
    assert payload["telemetry"]["warnings"] == ["cold corpus unavailable; using hot places"]
    assert str(manifest_path) not in response.body.decode()
