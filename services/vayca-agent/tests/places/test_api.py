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
async def test_public_places_bridge_path_still_requires_itinerary_grant():
    settings = Settings(app_env="production", public_channel_only=True)
    app = create_app(settings=settings, coordinator=FakeCoordinator())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(f"/itinerary/api/places/plans/{uuid4()}")

    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_day_uses_hot_places_when_corpus_config_is_unavailable(monkeypatch, tmp_path):
    from vayca_agent.api import places as places_api

    tenant_id, user_id, trip_id = uuid4(), uuid4(), uuid4()
    coordinator = _Coordinator()
    auth = (coordinator, (tenant_id, user_id, trip_id), "token")
    manifest_path = tmp_path / "missing-corpus.json"
    manifest_path.write_text(
        json.dumps({"release_path": "/licensed/release.parquet", "release_id": "unlicensed"}),
        encoding="utf-8",
    )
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


@pytest.mark.asyncio
async def test_get_places_plan_returns_scoped_snapshot_with_map_links(monkeypatch):
    from vayca_agent.api import places as places_api
    from vayca_agent.db.models import DomainEvent

    tenant_id, user_id, trip_id, plan_id = uuid4(), uuid4(), uuid4(), uuid4()
    row = DomainEvent(
        id=plan_id,
        tenant_id=tenant_id,
        actor_user_id=user_id,
        aggregate_type="trip",
        aggregate_id=trip_id,
        event_type="places.plan_generated",
        payload={
            "visits": [
                {
                    "place_id": "first",
                    "metadata": {"latitude": 37.78, "longitude": -122.42},
                }
            ],
            "telemetry": {"external_enrichment_calls": 0},
        },
    )

    class Session:
        async def scalar(self, _statement):
            return row

    class Repository:
        session = Session()

    class Uow:
        repository = Repository()

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

    class Coordinator:
        def _unit_of_work(self):
            return Uow()

    async def fake_scope(repository, token):
        assert token == "token"
        return tenant_id, user_id, trip_id

    monkeypatch.setattr(places_api, "grant_scope", fake_scope)
    response = await places_api.get_places_plan(
        plan_id, auth=(Coordinator(), (tenant_id, user_id, trip_id), "token")
    )

    payload = json.loads(response.body)
    assert payload["plan_id"] == str(plan_id)
    assert payload["itinerary"]["visits"][0]["map_url"].startswith(
        "https://www.google.com/maps/search/"
    )
    assert payload["telemetry"] == {"external_enrichment_calls": 0}


def test_places_views_add_map_links_without_returning_a_provider_key():
    from vayca_agent.api.places import _with_map_links

    result = _with_map_links(
        {
            "plan_id": str(uuid4()),
            "itinerary": {
                "visits": [
                    {"place_id": "first", "metadata": {"latitude": 37.78, "longitude": -122.42}},
                    {"place_id": "second", "metadata": {"latitude": 37.79, "longitude": -122.41}},
                    {"place_id": "unknown", "metadata": {"latitude": "private"}},
                ]
            },
        }
    )

    first, second, unknown = result["itinerary"]["visits"]
    assert first["map_url"].startswith("https://www.google.com/maps/search/?api=1&query=")
    assert "directions_url" not in first
    assert second["directions_url"].startswith("https://www.google.com/maps/dir/?api=1&")
    assert "map_url" not in unknown
    assert "api_key" not in json.dumps(result)


def test_public_channel_only_allows_grant_scoped_places_bridge_paths():
    from vayca_agent.api.public_routes import allowed

    plan_path = f"/itinerary/api/places/plans/{uuid4()}"
    assert allowed("POST", "/itinerary/api/places/day")
    assert allowed("POST", "/itinerary/api/places/replan")
    assert allowed("POST", "/itinerary/api/reorder")
    assert allowed("GET", plan_path)
    assert not allowed("GET", "/itinerary/api/places/plans/not-a-uuid")


def test_public_channel_only_allows_agent_lab_worker_retry_path():
    from vayca_agent.api.public_routes import allowed

    assert allowed("POST", f"/v1/admin/lab/jobs/{uuid4()}/trigger")
    assert not allowed("POST", "/v1/admin/lab/jobs/not-a-uuid/trigger")
