from __future__ import annotations

import os
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from vayca_agent.db.models import Base, EvalBudgetReservation, Tenant
from vayca_agent.db.session import create_engine, create_session_factory
from vayca_agent.services.evaluation_budget import (
    EvaluationBudgetExceeded,
    UnknownModelPrice,
    budget_snapshot,
    evaluation_budget_scope,
    model_cost,
    request_input_utf8_bytes,
)
from vayca_agent.services.modeling import (
    ModelRequest,
    ModelRouter,
    ModelTask,
    ModelTier,
    OpenAIProvider,
)

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@pytest_asyncio.fixture
async def postgres_engine() -> AsyncEngine:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL is required for transactional budget tests")
    engine = create_engine(TEST_DATABASE_URL)
    async with engine.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        await connection.run_sync(Base.metadata.create_all)
    yield engine
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def _tenant(factory) -> Tenant:
    async with factory() as session:
        tenant = Tenant(slug=f"budget-{uuid4().hex}", name="Budget test")
        session.add(tenant)
        await session.commit()
        return tenant


class _Responses:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def create(self, **options):
        self.calls.append(options)
        return SimpleNamespace(
            id="response-1",
            output_text="ok",
            usage={"input_tokens": 4, "output_tokens": 3},
            output=[],
        )


class _Client:
    def __init__(self) -> None:
        self.responses = _Responses()


def test_model_pricing_is_explicit_and_cached_fallback_is_not_free() -> None:
    assert model_cost("openai:gpt-5.6-luna", 100, 10, 40) == Decimal("0.0000248")
    assert model_cost("gpt-4o-mini", 100, 0, 40) == Decimal("0.000015")
    assert model_cost("gpt-unknown", 100, 10) is None


def test_request_budget_uses_utf8_bytes() -> None:
    plain = request_input_utf8_bytes(ModelRequest([("human", "e")], ModelTask.FORMATTING.value))
    unicode_value = request_input_utf8_bytes(
        ModelRequest([("human", "é")], ModelTask.FORMATTING.value)
    )
    assert unicode_value == plain + 1


@pytest.mark.asyncio
async def test_router_reserves_once_and_settles_actual_usage(postgres_engine: AsyncEngine) -> None:
    factory = create_session_factory(postgres_engine)
    tenant = await _tenant(factory)
    client = _Client()
    provider = OpenAIProvider(client, "gpt-5.6-luna")
    router = ModelRouter({ModelTier.FAST: provider})
    request = ModelRequest(
        [("human", "café")],
        ModelTask.FORMATTING.value,
        reasoning_effort="low",
    )

    with evaluation_budget_scope(factory, tenant.id, "1.00"):
        response = await router.generate(request)

    assert response.provider_metadata["usage_available"] is True
    assert client.responses.calls[0]["reasoning"] == {"effort": "low"}
    assert client.responses.calls[0]["max_output_tokens"] == 2048
    snapshot = await budget_snapshot(factory, tenant.id, "1.00")
    assert Decimal(str(snapshot["reserved_usd"])) == Decimal("0")
    assert Decimal(str(snapshot["used_usd"])) == model_cost("gpt-5.6-luna", 4, 3)

    async with factory() as session:
        rows = list(
            await session.scalars(
                select(EvalBudgetReservation).where(EvalBudgetReservation.tenant_id == tenant.id)
            )
        )
    assert len(rows) == 1
    assert rows[0].status == "settled"


@pytest.mark.asyncio
async def test_unknown_price_blocks_before_call_and_uncertain_holds_capacity(
    postgres_engine: AsyncEngine,
) -> None:
    factory = create_session_factory(postgres_engine)
    tenant = await _tenant(factory)
    unknown_client = _Client()
    unknown = OpenAIProvider(unknown_client, "gpt-future")
    known = OpenAIProvider(_Client(), "gpt-5.6-luna")
    request = ModelRequest([], ModelTask.FORMATTING.value, max_output_tokens=1)

    with evaluation_budget_scope(factory, tenant.id, "1.00") as scope:
        with pytest.raises(UnknownModelPrice):
            await unknown.generate(request, tier=ModelTier.FAST)
        reservation = await scope.reserve_for(known, request)
        assert reservation is not None
        await scope.retain(reservation, reason="secret provider error")

    assert unknown_client.responses.calls == []
    snapshot = await budget_snapshot(factory, tenant.id, "1.00")
    assert Decimal(str(snapshot["reserved_usd"])) == reservation.reserved_cost_usd
    async with factory() as session:
        row = await session.scalar(
            select(EvalBudgetReservation).where(EvalBudgetReservation.id == reservation.id)
        )
    assert row is not None
    assert row.status == "uncertain"
    assert row.uncertainty_reason == "provider_error"


@pytest.mark.asyncio
async def test_reservation_rejects_daily_overage(postgres_engine: AsyncEngine) -> None:
    factory = create_session_factory(postgres_engine)
    tenant = await _tenant(factory)
    provider = SimpleNamespace(name="openai", model="gpt-5.6-luna")
    request = ModelRequest([], ModelTask.FORMATTING.value, max_output_tokens=2048)

    with evaluation_budget_scope(factory, tenant.id, "0.000001") as scope:
        with pytest.raises(EvaluationBudgetExceeded):
            await scope.reserve_for(provider, request)
