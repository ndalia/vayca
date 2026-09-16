"""Durability and runtime integration checks; never invoke paid providers."""

import asyncio
import importlib.util
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text

from vayca_agent.db.lab_accounts import LabMember, LabWorkspace
from vayca_agent.db.models import Base, EvalBudgetReservation, InboundWork
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.evaluation_budget import EvaluationBudgetExceeded
from vayca_agent.services.lab_runs import LabRun, LabRuns, _planning_model, _PlanningRouter
from vayca_agent.services.modeling import ModelRequest, ModelResponse, ModelRouter, ModelTier
from vayca_agent.services.runtime import Runtime


@pytest_asyncio.fixture
async def factory():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL required for Lab run durability tests")
    schema = "lab_runs_test_" + uuid4().hex
    admin = create_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield create_session_factory(engine)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


def service(factory, **kwargs):
    return LabRuns(factory, allowed_models={"test:selected"}, **kwargs)


async def create(
    runs,
    *,
    workspace=None,
    owner=None,
    mode="offline",
    kind="planning",
    config=None,
    model="test:selected",
):
    workspace, owner = workspace or uuid4(), owner or uuid4()
    async with runs.session_factory() as session, session.begin():
        if await session.get(LabWorkspace, workspace) is None:
            session.add(LabWorkspace(id=workspace, name="test"))
            await session.flush()
        if await session.get(LabMember, owner) is None:
            session.add(LabMember(id=owner, workspace_id=workspace, email=f"{owner}@example.test"))
    return await runs.create_run(
        workspace_id=workspace,
        owner_id=owner,
        mode=mode,
        model=model,
        kind=kind,
        configuration=config if config is not None else {"message": "Plan my trip"},
    )


async def test_worker_records_execution_version_separately_from_admission(factory, monkeypatch):
    monkeypatch.setattr(
        "vayca_agent.services.lab_runs.release_versions", lambda: {"commit": "admission"}
    )
    runs = service(factory)
    queued = await create(runs)
    monkeypatch.setattr(
        "vayca_agent.services.lab_runs.release_versions", lambda: {"commit": "execution"}
    )

    async def execute(runtime, row):
        persisted = await runs.get_run(
            workspace_id=UUID(queued["workspace_id"]), run_id=UUID(queued["id"])
        )
        assert persisted["artifacts"]["execution_versions"]["commit"] == "execution"
        return "completed", row.artifacts

    runs._execute = execute
    assert await runs.drain_once(None) == {"completed": 1}
    result = await runs.get_run(
        workspace_id=UUID(queued["workspace_id"]), run_id=UUID(queued["id"])
    )
    assert result["artifacts"]["versions"]["commit"] == "admission"
    assert result["artifacts"]["execution_versions"]["commit"] == "execution"


async def test_admission_is_global_atomic_and_retained_after_failure(factory):
    runs = service(factory, daily_limit_usd="0.10", reservation_usd="0.10")
    results = await asyncio.gather(
        *(create(runs, mode="live") for _ in range(4)), return_exceptions=True
    )
    admitted = [result for result in results if isinstance(result, dict)]
    assert len(admitted) == 1
    assert sum(isinstance(result, EvaluationBudgetExceeded) for result in results) == 3
    runs._execute = AsyncMock(side_effect=RuntimeError("secret must not be stored"))
    assert await runs.drain_once(Runtime(ApplicationCoordinator(factory), graph=None)) == {
        "failed": 1
    }
    assert await runs.drain_once(None) == {}
    runs._execute.assert_awaited_once()
    row = await runs.get_run(
        workspace_id=UUID(admitted[0]["workspace_id"]), run_id=UUID(admitted[0]["id"])
    )
    assert row["artifacts"]["cost"] is None
    assert row["artifacts"]["error_code"] == "RUN_FAILED"
    with pytest.raises(EvaluationBudgetExceeded):
        await create(runs, mode="live")


async def test_claim_excludes_duplicates_and_stale_worker_cannot_finish(factory):
    runs = service(factory)
    created = await create(runs)
    claims = await asyncio.gather(*(runs._claim() for _ in range(5)))
    assert sum(row is not None for row in claims) == 1
    claim = next(row for row in claims if row is not None)
    assert await runs._save(claim, {"report": "durable", "cost": None})
    visible = await runs.get_run(workspace_id=claim.workspace_id, run_id=claim.id)
    assert visible["status"] == "running" and visible["artifacts"]["report"] == "durable"
    async with factory() as session, session.begin():
        row = await session.get(LabRun, claim.id)
        row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert await runs.recover_stale() == 1
    assert not await runs._save(claim, {"report": "late"})
    await runs._finish(claim, "completed")
    final = await runs.get_run(workspace_id=claim.workspace_id, run_id=UUID(created["id"]))
    assert final["status"] == "timeout"
    assert final["artifacts"]["report"] == "durable"
    assert await runs._claim() is None


async def test_planning_uses_real_agent_lab_and_owned_followup(factory, monkeypatch):
    from vayca_agent.services.agent_lab import AgentLab

    runs = service(factory)
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    workspace, owner = uuid4(), uuid4()
    created = await create(runs, workspace=workspace, owner=owner)
    assert await runs.drain_once(runtime) == {"completed": 1}
    result = await runs.get_run(workspace_id=workspace, run_id=UUID(created["id"]))
    assert result["session_id"]
    assert result["artifacts"]["view"]["mode"] == "mock"
    assert result["artifacts"]["view"]["transcript"]
    assert result["model_calls"] == 0
    actual_view = AgentLab.view

    async def view_with_prior_calls(lab, session_id):
        view = await actual_view(lab, session_id)
        if view["runs"]:
            view["runs"][0]["model_calls"] = 7
        return view

    monkeypatch.setattr(AgentLab, "view", view_with_prior_calls)
    config = {"message": "Paris", "session_id": result["session_id"]}
    with pytest.raises(ValueError, match="owned completed session"):
        await create(runs, workspace=workspace, config=config)
    with pytest.raises(ValueError, match="owned completed session"):
        await create(runs, owner=owner, config=config)
    followup = await create(runs, workspace=workspace, owner=owner, config=config)
    assert await runs.drain_once(runtime) == {"completed": 1}
    result = await runs.get_run(workspace_id=workspace, run_id=UUID(followup["id"]))
    assert result["artifacts"]["view"]["final_state"]["pending_question"] == "dates"
    assert result["model_calls"] == 0  # The earlier turn's seven calls are excluded.
    assert await runs.get_run(workspace_id=uuid4(), run_id=UUID(followup["id"])) is None
    assert len(await runs.list_runs(workspace_id=workspace, owner_id=owner)) == 2
    async with factory() as session:
        work = list(await session.scalars(select(InboundWork)))
    assert len(work) == 2
    assert all(row.envelope["metadata"]["evaluation_inline"] is True for row in work)


async def test_read_recovery_is_scoped_and_preserves_active_leases(factory):
    runs = service(factory)
    workspace, owner = uuid4(), uuid4()
    records = [
        await create(runs, workspace=workspace, owner=owner),
        await create(runs, workspace=workspace, owner=owner),
        await create(runs, workspace=workspace),
        await create(runs),
        await create(runs, workspace=workspace, owner=owner),
    ]
    ids = [UUID(record["id"]) for record in records]
    async with factory() as session, session.begin():
        for index, run_id in enumerate(ids):
            row = await session.get(LabRun, run_id)
            row.status = "running"
            row.claim_token = uuid4()
            row.artifacts = {"report": "saved"}
            row.lease_expires_at = datetime.now(UTC) + timedelta(seconds=60 if index == 4 else -60)

    assert await runs.get_run(workspace_id=workspace, run_id=ids[3]) is None
    result = await runs.get_run(workspace_id=workspace, run_id=ids[0])
    assert result["status"] == "timeout"
    assert result["artifacts"] == {"report": "saved", "error_code": "LEASE_EXPIRED"}
    async with factory() as session:
        assert (await session.get(LabRun, ids[1])).status == "running"
    listed = await runs.list_runs(workspace_id=workspace, owner_id=owner)
    assert {row["id"]: row["status"] for row in listed} == {
        str(ids[0]): "timeout",
        str(ids[1]): "timeout",
        str(ids[4]): "running",
    }
    async with factory() as session:
        assert (await session.get(LabRun, ids[2])).status == "running"
        assert (await session.get(LabRun, ids[3])).status == "running"
    await runs.list_runs(workspace_id=workspace)
    async with factory() as session:
        assert (await session.get(LabRun, ids[2])).status == "timeout"
        assert (await session.get(LabRun, ids[3])).status == "running"


async def test_same_session_runs_are_serialized(factory):
    runs = service(factory)
    first = await create(runs)
    session_id = uuid4()
    async with factory() as session, session.begin():
        row = await session.get(LabRun, UUID(first["id"]))
        row.session_id, row.status = session_id, "completed"
    for _ in range(2):
        await create(
            runs,
            workspace=UUID(first["workspace_id"]),
            owner=UUID(first["owner_id"]),
            config={"message": "next", "session_id": str(session_id)},
        )
    claims = await asyncio.gather(runs._claim(), runs._claim())
    assert sum(row is not None for row in claims) == 1


async def test_next_day_claim_rechecks_admission(factory):
    runs = service(factory, daily_limit_usd="0.10")
    old = await create(runs, mode="live")
    async with factory() as session, session.begin():
        row = await session.get(LabRun, UUID(old["id"]))
        row.admission_date = (datetime.now(UTC) - timedelta(days=1)).date()
    await create(runs, mode="live")
    claim = await runs._claim()
    assert str(claim.id) == old["id"]
    assert claim.status == "skipped"
    assert claim.artifacts["error_code"] == "ADMISSION_EXHAUSTED"


async def test_offline_replan_and_batch_persist_runner_artifacts(factory):
    runs = service(factory)
    one = await create(runs, kind="replanning", config={})
    batch = await create(runs, kind="batch", config={"count": 2, "seed": 5})
    assert await runs.drain_once(None) == {"completed": 2}
    for created in (one, batch):
        result = await runs.get_run(
            workspace_id=UUID(created["workspace_id"]), run_id=UUID(created["id"])
        )
        assert "report.md" in result["artifacts"]["files"]
        assert result["artifacts"]["cost"] is None
        if created["kind"] == "replanning":
            assert result["artifacts"]["scenario"]["case_id"] == "delayed_arrival_001"
            assert result["artifacts"]["scenario"]["trip"]["protected_item_ids"]
    assert result["artifacts"]["files"]["summary.json"]["counts"]["cases"] == 2
    with pytest.raises(ValueError):
        await create(runs, kind="batch", config={"count": 11})
    with pytest.raises(ValueError):
        await create(runs, config={"message": "x", "model": "unapproved"})


async def test_planning_provider_pins_model_and_bounds_actual_calls():
    from vayca_agent.services.agent_lab import AgentLab

    response = ModelResponse(provider="test", model="selected", tier=ModelTier.FAST, text="ok")
    provider = SimpleNamespace(
        name="test", model_id="test:selected", generate=AsyncMock(return_value=response)
    )
    original = ModelRouter({ModelTier.REASONING: provider})
    coordinator = SimpleNamespace(
        model_router=original, recommendation_provider=None, planning_model=None
    )
    runtime = SimpleNamespace(coordinator=coordinator)
    row = SimpleNamespace(mode="live", model="test:selected", artifacts={})
    request = ModelRequest([], "formatting")
    async with _planning_model(AgentLab(runtime), row):
        for _ in range(20):
            assert (await coordinator.model_router.generate(request)).model == "selected"
        with pytest.raises(Exception):
            await coordinator.model_router.generate(request)
    assert provider.generate.await_count == 20
    assert coordinator.model_router is original
    assert row.artifacts["model_calls"] == 20


async def test_provider_failure_cannot_retry_and_tool_reservations_are_bounded():
    provider = SimpleNamespace(
        name="test", model="selected", generate=AsyncMock(side_effect=RuntimeError("failed"))
    )
    bounded = _PlanningRouter(provider)
    request = ModelRequest([], "formatting")
    with pytest.raises(RuntimeError):
        await bounded.generate(request)
    with pytest.raises(ValueError):
        await bounded.generate(request)
    provider.generate.assert_awaited_once()
    bounded = _PlanningRouter(provider)
    request = ModelRequest(
        [], "formatting", tool_definitions=[{"type": "web_search"}], metadata={"max_tool_calls": 21}
    )
    with pytest.raises(ValueError, match="tool call limit"):
        await bounded.generate(request)
    assert bounded.calls == 0


async def test_worker_preserves_normal_poll_and_drains_lab_first(monkeypatch):
    from vayca_agent import main
    from vayca_agent.services import lab_runs as lab_runs_module
    from vayca_agent.services.agent_lab import LAB_TENANT_ID

    path = Path(__file__).resolve().parents[2] / "scripts" / "run_inbox_worker.py"
    spec = importlib.util.spec_from_file_location("lab_test_worker", path)
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    container = SimpleNamespace(settings=SimpleNamespace(agent_lab_only=False), aclose=AsyncMock())
    monkeypatch.setattr(main, "_default_container", AsyncMock(return_value=container))
    monkeypatch.setattr(worker, "get_settings", lambda: None)
    poll = AsyncMock()
    monkeypatch.setattr(worker, "poll", poll)
    tenant = uuid4()
    await worker.run(tenant, False)
    poll.assert_awaited_once_with(container, tenant, once=False)
    events = []
    container.settings = SimpleNamespace(
        agent_lab_only=True,
        agent_lab_accounts_enabled=True,
        agent_lab_allowed_models="test:selected",
        agent_lab_daily_model_budget_usd="1.00",
    )
    container.session_factory, container.coordinator = object(), object()
    lab = SimpleNamespace(_uow=lambda: AsyncMock(), _ensure_tenant=AsyncMock())
    monkeypatch.setattr(worker, "AgentLab", lambda runtime: lab)
    monkeypatch.setattr(
        lab_runs_module,
        "LabRuns",
        lambda *args, **kwargs: SimpleNamespace(
            drain_once=AsyncMock(side_effect=lambda *args, **kwargs: events.append("lab"))
        ),
    )
    monkeypatch.setattr(
        worker, "poll", AsyncMock(side_effect=lambda *args, **kwargs: events.append("inbox"))
    )
    await worker.run(LAB_TENANT_ID, True)
    assert events == ["lab"]

    def no_queue(*args, **kwargs):
        raise AssertionError("legacy workers must not access the Lab queue")

    monkeypatch.setattr(lab_runs_module, "LabRuns", no_queue)
    for settings in (
        SimpleNamespace(agent_lab_only=True, agent_lab_accounts_enabled=False),
        SimpleNamespace(agent_lab_only=True),
    ):
        container.settings = settings
        legacy_poll = AsyncMock()
        monkeypatch.setattr(worker, "poll", legacy_poll)
        await worker.run(LAB_TENANT_ID, False)
        legacy_poll.assert_awaited_once_with(container, LAB_TENANT_ID, once=False)


async def test_all_live_kinds_use_one_authoritative_reservation_per_call(factory):
    from vayca_agent.services.agent_lab import AgentLab

    client = SimpleNamespace(
        responses=SimpleNamespace(
            create=AsyncMock(
                return_value=SimpleNamespace(
                    id="fake",
                    output_text="ok",
                    usage={"input_tokens": 4, "output_tokens": 3},
                    output=[],
                )
            )
        )
    )
    runtime = Runtime(ApplicationCoordinator(factory), graph=None)
    runtime.coordinator.recommendation_client = client
    runtime.coordinator.model_router = ModelRouter({})
    runs = LabRuns(factory, allowed_models={"openai:gpt-4o-mini"})

    async def execute(runtime, row):
        async with _planning_model(AgentLab(runtime), row):
            response = await runtime.coordinator.model_router.generate(
                ModelRequest([], "formatting")
            )
            assert response.model == "gpt-4o-mini"
        return "completed", row.artifacts

    runs._execute = execute
    for kind, config in (
        ("planning", {"message": "hello"}),
        ("replanning", {}),
        ("batch", {"count": 2}),
    ):
        await create(runs, mode="live", kind=kind, config=config, model="openai:gpt-4o-mini")
    assert await runs.drain_once(runtime) == {"completed": 3}
    async with factory() as session:
        reservations = list(await session.scalars(select(EvalBudgetReservation)))
    assert len(reservations) == 3
    assert all(row.status == "settled" and row.settled_cost_usd > 0 for row in reservations)
    assert client.responses.create.await_count == 3


async def test_cancellation_preserves_partial_artifacts_without_retry(factory):
    runs = service(factory)
    created = await create(runs, kind="batch", config={"count": 2})

    async def interrupted(runtime, row):
        row.artifacts = {**row.artifacts, "files": {"runs/first/run.json": {"status": "completed"}}}
        raise asyncio.CancelledError

    runs._execute = AsyncMock(side_effect=interrupted)
    with pytest.raises(asyncio.CancelledError):
        await runs.drain_once(None)
    row = await runs.get_run(workspace_id=UUID(created["workspace_id"]), run_id=UUID(created["id"]))
    assert row["status"] == "interrupted"
    assert row["artifacts"]["files"]["runs/first/run.json"]["status"] == "completed"
    assert await runs.drain_once(None) == {}
    runs._execute.assert_awaited_once()


async def test_versions_are_snapshotted_and_run_metrics_are_evidence_based(factory, monkeypatch):
    from vayca_agent.services import lab_evidence

    commit = "a" * 40
    monkeypatch.setenv("VAYCA_RELEASE_COMMIT", commit)
    monkeypatch.setattr(
        lab_evidence.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout=""),
    )
    runs = service(factory)
    created = await create(runs)
    versions = created["artifacts"]["versions"]
    assert versions["commit"] == commit
    assert versions["immutable"] is True
    assert all(versions[key] for key in ("prompt", "rubric", "policy", "schema_expected"))
    assert created["latency_ms"] is None
    assert created["model_calls"] is None
    monkeypatch.setenv("VAYCA_RELEASE_COMMIT", "b" * 40)
    assert await runs.drain_once(Runtime(ApplicationCoordinator(factory), graph=None)) == {
        "completed": 1
    }
    async with factory() as session, session.begin():
        row = await session.get(LabRun, UUID(created["id"]))
        row.finished_at = row.started_at + timedelta(milliseconds=1250)
    result = await runs.get_run(
        workspace_id=UUID(created["workspace_id"]), run_id=UUID(created["id"])
    )
    assert result["artifacts"]["versions"] == versions
    assert result["latency_ms"] == 1250
    assert result["model_calls"] == 0
    listed = await runs.list_runs(workspace_id=UUID(created["workspace_id"]))
    assert listed[0]["latency_ms"] == 1250
    assert listed[0]["model_calls"] == 0
