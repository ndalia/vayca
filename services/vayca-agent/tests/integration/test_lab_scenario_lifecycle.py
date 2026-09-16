"""Authenticated saved-scenario lifecycle and migration checks."""

import importlib.util
import os
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, select, text

from vayca_agent.config import Settings
from vayca_agent.db.lab_accounts import LabMember
from vayca_agent.db.lab_runs import LabRun
from vayca_agent.db.models import Base
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.lab.evaluation import CHECKS
from vayca_agent.main import create_app
from vayca_agent.services.lab_auth import WORKSPACE_ID, LabAuth

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL is required for saved Lab scenario integration tests",
)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        agent_lab_enabled=True,
        agent_lab_only=True,
        agent_lab_accounts_enabled=True,
        agent_lab_owner_email="owner@example.test",
        admin_username="legacy",
        admin_password="old-admin-password",
        agent_lab_base_url="http://test",
        public_channel_only=True,
    )


@pytest_asyncio.fixture
async def database():
    url = os.environ.get("TEST_DATABASE_URL")
    assert url
    schema = "lab_scenario_versions_" + uuid4().hex
    admin = create_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield create_session_factory(engine), engine
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


def _app(factory, settings):
    from vayca_agent.api.dependencies import AppContainer

    return create_app(
        settings=settings,
        container=AppContainer(
            settings=settings,
            coordinator=SimpleNamespace(),
            session_factory=factory,
        ),
    )


async def _sign_in(client: httpx.AsyncClient) -> str:
    response = await client.post(
        "/v1/admin/lab/auth/login",
        json={"email": "owner@example.test", "password": "owner-password-1234"},
    )
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _csrf(token: str) -> dict[str, str]:
    return {"X-CSRF-Token": token}


async def _insert_run(
    factory, *, owner_id: UUID, artifacts: dict, kind: str = "replanning"
) -> UUID:
    async with factory() as session, session.begin():
        row = LabRun(
            workspace_id=WORKSPACE_ID,
            owner_id=owner_id,
            visibility="personal",
            kind=kind,
            mode="offline",
            status="completed",
            configuration={"case_id": "delayed_arrival_001"},
            artifacts=artifacts,
            reservation_usd=Decimal("0"),
        )
        session.add(row)
        await session.flush()
        return row.id


@pytest.mark.asyncio
async def test_saved_scenario_auth_persistence_run_link_and_comparison(database):
    factory, engine = database
    settings = _settings()
    await LabAuth(factory, settings).bootstrap(
        "owner@example.test", "owner-password-1234", "old-admin-password"
    )
    async with factory() as session:
        owner = await session.scalar(
            select(LabMember).where(LabMember.workspace_id == WORKSPACE_ID)
        )
    assert owner is not None
    from vayca_agent.lab.scenario import load_reference_bundle

    scenario = load_reference_bundle().scenario.model_dump(mode="json")
    artifacts = {
        "scenario": scenario,
        "files": {
            "evaluation.json": {
                "status": "completed",
                "findings": [{"check_id": key, "status": "failed"} for key in CHECKS],
            }
        },
    }
    baseline_id = await _insert_run(factory, owner_id=owner.id, artifacts=artifacts)
    candidate_artifacts = deepcopy(artifacts)
    candidate_artifacts["files"]["evaluation.json"]["findings"][0]["status"] = "passed"
    candidate_id = await _insert_run(factory, owner_id=owner.id, artifacts=candidate_artifacts)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(factory, settings)), base_url="http://test"
    ) as client:
        assert (await client.get("/v1/admin/lab/scenario-versions")).status_code == 401
        csrf = await _sign_in(client)
        denied = await client.post(
            "/v1/admin/lab/scenario-versions", json={"title": "Saved", "scenario": scenario}
        )
        assert denied.status_code == 403

        created = await client.post(
            "/v1/admin/lab/scenario-versions",
            json={"title": "Saved", "scenario": scenario},
            headers=_csrf(csrf),
        )
        assert created.status_code == 201, created.text
        version = created.json()["version"]
        assert version["scenario"] == scenario
        assert version["visibility"] == "personal"
        assert version["source_run_id"] is None

        listed = await client.get("/v1/admin/lab/scenario-versions")
        assert listed.status_code == 200
        assert listed.json()["versions"][0]["id"] == version["id"]
        detail = await client.get(f"/v1/admin/lab/scenario-versions/{version['id']}")
        assert detail.json()["version"]["fingerprint"] == version["fingerprint"]

        linked = await client.post(
            "/v1/admin/lab/scenario-versions",
            json={
                "title": "From run",
                "scenario": scenario,
                "source_run_id": str(baseline_id),
            },
            headers=_csrf(csrf),
        )
        assert linked.status_code == 201, linked.text
        assert linked.json()["version"]["source_run_id"] == str(baseline_id)

        saved_run = await client.post(
            "/v1/admin/lab/runs",
            json={
                "kind": "replanning",
                "mode": "offline",
                "scenario_version_id": version["id"],
            },
            headers=_csrf(csrf),
        )
        assert saved_run.status_code == 202, saved_run.text
        assert saved_run.json()["run"]["scenario_version_id"] == version["id"]
        assert (
            saved_run.json()["run"]["artifacts"]["scenario_fingerprint"] == version["fingerprint"]
        )

        regression = await client.post(
            f"/v1/admin/lab/runs/{baseline_id}/regression",
            json={"title": "Exact regression"},
            headers=_csrf(csrf),
        )
        assert regression.status_code == 201, regression.text
        assert regression.json()["version"]["source_run_id"] == str(baseline_id)

        comparison = await client.get(
            f"/v1/admin/lab/runs/{candidate_id}/compare",
            params={"baseline_id": str(baseline_id)},
        )
        assert comparison.status_code == 200, comparison.text
        assert any(
            finding["change"] == "improved"
            for finding in comparison.json()["comparison"]["findings"]
        )

    async with engine.begin() as connection:

        def inspect_schema(sync_connection):
            inspector = inspect(sync_connection)
            return (
                "lab_scenario_versions" in inspector.get_table_names(),
                {item["name"] for item in inspector.get_indexes("lab_runs")},
                {item["name"] for item in inspector.get_columns("lab_runs")},
            )

        has_table, indexes, columns = await connection.run_sync(inspect_schema)
    assert has_table
    assert "ix_lab_runs_scenario_version" in indexes
    assert "scenario_version_id" in columns


@pytest.mark.asyncio
async def test_saved_scenario_migration_is_idempotent(database):
    factory, engine = database
    await LabAuth(factory, _settings()).bootstrap(
        "owner@example.test", "owner-password-1234", "old-admin-password"
    )
    async with factory() as session:
        owner = await session.scalar(select(LabMember).where(LabMember.role == "owner"))
    existing_run_id = await _insert_run(
        factory, owner_id=owner.id, artifacts={"migration_proof": "retained"}
    )
    path = Path(__file__).parents[2] / "migrations/versions/0031_lab_scenario_versions.py"
    spec = importlib.util.spec_from_file_location("lab_scenario_migration", path)
    migration = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(migration)

    def migrate(connection, direction):
        with Operations.context(MigrationContext.configure(connection)):
            getattr(migration, direction)()

    async with engine.begin() as connection:
        await connection.run_sync(migrate, "downgrade")
        await connection.run_sync(migrate, "upgrade")
        await connection.run_sync(migrate, "upgrade")

        def schema(sync_connection):
            inspector = inspect(sync_connection)
            return (
                "lab_scenario_versions" in inspector.get_table_names(),
                {item["name"] for item in inspector.get_columns("lab_runs")},
                {item["name"] for item in inspector.get_indexes("lab_runs")},
            )

        has_table, columns, indexes = await connection.run_sync(schema)
    assert has_table
    assert "scenario_version_id" in columns
    assert "ix_lab_runs_scenario_version" in indexes
    async with factory() as session:
        retained = await session.get(LabRun, existing_run_id)
        assert retained.artifacts == {"migration_proof": "retained"}
        assert retained.scenario_version_id is None
