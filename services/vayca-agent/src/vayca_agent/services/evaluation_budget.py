"""Tenant-scoped daily admission and accounting for paid evaluation calls."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text

from vayca_agent.db.models import EvalBudgetReservation

MAX_OUTPUT_TOKENS = 2048
_MILLION = Decimal("1000000")
_UNCERTAINTY_REASONS = frozenset({"provider_error", "unknown_pricing", "usage_unavailable"})


@dataclass(frozen=True, slots=True)
class ModelPricing:
    input_usd_per_million: Decimal
    output_usd_per_million: Decimal
    cached_input_usd_per_million: Decimal | None = None


_MODEL_PRICING = {
    "gpt-4o-mini": ModelPricing(Decimal("0.15"), Decimal("0.60")),
    "gpt-4.1-mini": ModelPricing(Decimal("0.40"), Decimal("1.60")),
    "gpt-5.6-luna": ModelPricing(
        Decimal("0.20"), Decimal("1.20"), cached_input_usd_per_million=Decimal("0.02")
    ),
}


def _model_key(model: str) -> str:
    return str(model).rsplit("/", 1)[-1].rsplit(":", 1)[-1]


def model_pricing(model: str) -> ModelPricing | None:
    """Return the pinned price card, or ``None`` when pricing is not known."""

    return _MODEL_PRICING.get(_model_key(model))


def model_cost(
    model: str, input_tokens: int, output_tokens: int, cached_tokens: int = 0
) -> Decimal | None:
    """Calculate a provider estimate without treating an unknown model as free."""

    pricing = model_pricing(model)
    if pricing is None:
        return None
    input_tokens = max(int(input_tokens or 0), 0)
    output_tokens = max(int(output_tokens or 0), 0)
    cached_tokens = min(max(int(cached_tokens or 0), 0), input_tokens)
    uncached_tokens = input_tokens - cached_tokens
    input_cost = Decimal(uncached_tokens) * pricing.input_usd_per_million
    if pricing.cached_input_usd_per_million is not None:
        input_cost += Decimal(cached_tokens) * pricing.cached_input_usd_per_million
    else:
        input_cost += Decimal(cached_tokens) * pricing.input_usd_per_million
    return (input_cost + Decimal(output_tokens) * pricing.output_usd_per_million) / _MILLION


def model_cost_status(model: str) -> str:
    return "known" if model_pricing(model) is not None else "unknown"


class EvaluationBudgetError(ValueError):
    """A paid evaluation call cannot be admitted safely."""


class EvaluationBudgetExceeded(EvaluationBudgetError):
    """The daily limit would be exceeded by a conservative reservation."""


class UnknownModelPrice(EvaluationBudgetError):
    """A paid model has no pinned price card."""


@dataclass(frozen=True, slots=True)
class EvaluationBudgetScope:
    session_factory: Callable[[], Any]
    tenant_id: UUID
    limit_usd: Decimal

    @staticmethod
    def prepare_request(request: Any) -> Any:
        requested = getattr(request, "max_output_tokens", None)
        if requested is None:
            bounded = MAX_OUTPUT_TOKENS
        else:
            bounded = int(requested)
            if bounded < 0:
                raise ValueError("max_output_tokens must be non-negative")
            bounded = min(bounded, MAX_OUTPUT_TOKENS)
        if requested == bounded:
            return request
        try:
            return replace(request, max_output_tokens=bounded)
        except TypeError:
            return request

    async def reserve_for(self, provider: Any, request: Any) -> EvalBudgetReservation | None:
        if not is_paid_provider(provider):
            return None
        request = self.prepare_request(request)
        provider_name = str(getattr(provider, "name", "") or "unknown")
        model = str(getattr(provider, "model_id", getattr(provider, "model", "unknown")))
        if model_pricing(model) is None:
            raise UnknownModelPrice(f"unknown paid model price: {provider_name}/{model}")
        return await self.reserve(
            provider=provider_name,
            model=model,
            input_bytes=request_input_utf8_bytes(request),
            max_output_tokens=int(getattr(request, "max_output_tokens", MAX_OUTPUT_TOKENS)),
        )

    async def reserve(
        self,
        *,
        provider: str,
        model: str,
        input_bytes: int,
        max_output_tokens: int = MAX_OUTPUT_TOKENS,
    ) -> EvalBudgetReservation:
        if model_pricing(model) is None:
            raise UnknownModelPrice(f"unknown paid model price: {provider}/{model}")
        if input_bytes < 0:
            raise ValueError("input_bytes must be non-negative")
        if not 0 <= max_output_tokens <= MAX_OUTPUT_TOKENS:
            raise ValueError(f"max_output_tokens must be between 0 and {MAX_OUTPUT_TOKENS}")
        reserved_cost = model_cost(model, input_bytes, max_output_tokens)
        assert reserved_cost is not None
        usage_date = datetime.now(UTC).date()
        async with self.session_factory() as session:
            async with session.begin():
                await _lock_budget_day(session, self.tenant_id, usage_date)
                used, outstanding = await _totals(session, self.tenant_id, usage_date)
                if used + outstanding + reserved_cost > self.limit_usd:
                    raise EvaluationBudgetExceeded(
                        "evaluation budget is exhausted: "
                        f"${used + outstanding + reserved_cost} would exceed ${self.limit_usd}"
                    )
                row = EvalBudgetReservation(
                    tenant_id=self.tenant_id,
                    usage_date=usage_date,
                    provider=provider,
                    model=model,
                    reserved_cost_usd=reserved_cost,
                    status="reserved",
                    input_bytes=input_bytes,
                    max_output_tokens=max_output_tokens,
                )
                session.add(row)
                await session.flush()
                return row

    async def settle_response(self, reservation: EvalBudgetReservation, response: Any) -> bool:
        if getattr(response, "error", None):
            await self.retain(reservation, reason="provider_error")
            return False
        metadata = getattr(response, "provider_metadata", {})
        if isinstance(metadata, Mapping) and metadata.get("cost_status") == "unknown":
            await self.retain(reservation, reason="unknown_pricing")
            return False
        if not isinstance(metadata, Mapping) or metadata.get("usage_available") is not True:
            await self.retain(reservation, reason="usage_unavailable")
            return False
        input_tokens = _response_tokens(response, "input_tokens")
        output_tokens = _response_tokens(response, "output_tokens")
        cached_tokens = _response_tokens(response, "cached_tokens")
        if input_tokens is None or output_tokens is None or cached_tokens is None:
            await self.retain(reservation, reason="usage_unavailable")
            return False
        actual_cost = model_cost(reservation.model, input_tokens, output_tokens, cached_tokens)
        if actual_cost is None:
            await self.retain(reservation, reason="unknown_pricing")
            return False
        await self.settle(
            reservation,
            actual_cost,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
        )
        return True

    async def settle(
        self,
        reservation: EvalBudgetReservation,
        settled_cost: Decimal,
        *,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_tokens: int | None = None,
    ) -> None:
        settled_cost = Decimal(str(settled_cost))
        if not settled_cost.is_finite() or settled_cost < 0:
            raise ValueError("settled cost must be finite and non-negative")
        async with self.session_factory() as session:
            async with session.begin():
                row = await session.scalar(
                    select(EvalBudgetReservation)
                    .where(
                        EvalBudgetReservation.tenant_id == self.tenant_id,
                        EvalBudgetReservation.id == reservation.id,
                    )
                    .with_for_update()
                )
                if row is None or row.settled_cost_usd is not None:
                    return
                row.settled_cost_usd = settled_cost
                row.status = "settled"
                row.actual_input_tokens = input_tokens
                row.actual_output_tokens = output_tokens
                row.actual_cached_tokens = cached_tokens
                row.uncertainty_reason = None

    async def retain(self, reservation: EvalBudgetReservation, *, reason: str) -> None:
        async with self.session_factory() as session:
            async with session.begin():
                row = await session.scalar(
                    select(EvalBudgetReservation)
                    .where(
                        EvalBudgetReservation.tenant_id == self.tenant_id,
                        EvalBudgetReservation.id == reservation.id,
                    )
                    .with_for_update()
                )
                if row is None or row.settled_cost_usd is not None:
                    return
                row.status = "uncertain"
                row.uncertainty_reason = (
                    reason if reason in _UNCERTAINTY_REASONS else "provider_error"
                )


_evaluation_budget_scope: ContextVar[EvaluationBudgetScope | None] = ContextVar(
    "evaluation_budget_scope", default=None
)
_active_budget_invocations: ContextVar[frozenset[tuple[int, int]]] = ContextVar(
    "active_evaluation_budget_invocations", default=frozenset()
)


@contextmanager
def evaluation_budget_scope(
    session_factory: Callable[[], Any], tenant_id: UUID, limit: Decimal | str | float
) -> Iterator[EvaluationBudgetScope]:
    """Budget only model calls in this logical evaluation context."""

    value = Decimal(str(limit))
    if not value.is_finite() or value < 0:
        raise ValueError("evaluation budget must be finite and non-negative")
    scope = EvaluationBudgetScope(session_factory, tenant_id, value)
    token = _evaluation_budget_scope.set(scope)
    try:
        yield scope
    finally:
        _evaluation_budget_scope.reset(token)


def is_paid_provider(provider: Any) -> bool:
    """Treat local/test adapters as free and fail closed for other adapters."""

    if getattr(provider, "local", False) is True:
        return False
    name = str(getattr(provider, "name", provider) or "").casefold()
    return name not in {"ollama", "local", "mock", "fake", "test"} and not name.startswith(
        "ollama:"
    )


def request_input_utf8_bytes(request: Any) -> int:
    """Use serialized UTF-8 bytes as a deliberately conservative token ceiling."""

    schema = getattr(request, "response_schema", None)
    schema = (
        schema.model_json_schema()
        if callable(getattr(schema, "model_json_schema", None))
        else schema
    )
    payload = {
        "messages": getattr(request, "messages", None),
        "tools": getattr(request, "tool_definitions", ()),
        "tool_choice": getattr(request, "tool_choice", None),
        "response_schema": schema,
    }
    try:
        encoded = json.dumps(
            payload,
            default=_json_default,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError):
        encoded = repr(payload).encode("utf-8")
    return len(encoded)


async def invoke_with_evaluation_budget(
    provider: Any,
    request: Any,
    invocation: Callable[[Any], Awaitable[Any]],
) -> Any:
    """Reserve, invoke, and settle once; nested router/provider hooks deduplicate."""

    scope = _evaluation_budget_scope.get()
    if scope is None or not is_paid_provider(provider):
        return await invocation(request)
    request = scope.prepare_request(request)
    key = (id(provider), id(request))
    active = _active_budget_invocations.get()
    if key in active:
        return await invocation(request)
    reservation = await scope.reserve_for(provider, request)
    assert reservation is not None
    token = _active_budget_invocations.set(active | {key})
    try:
        try:
            response = await invocation(request)
        except BaseException:
            try:
                await scope.retain(reservation, reason="provider_error")
            except Exception:
                pass
            raise
    finally:
        _active_budget_invocations.reset(token)
    try:
        await scope.settle_response(reservation, response)
    except Exception:
        # The committed reservation remains outstanding if settlement cannot be recorded.
        pass
    return response


async def budget_snapshot(
    session_factory: Callable[[], Any], tenant_id: UUID, limit: Decimal | str | float
) -> dict[str, str | bool]:
    """Return settled use, outstanding holds, and remaining daily capacity."""

    value = Decimal(str(limit))
    if not value.is_finite() or value < 0:
        raise ValueError("evaluation budget must be finite and non-negative")
    usage_date = datetime.now(UTC).date()
    async with session_factory() as session:
        used, outstanding = await _totals(session, tenant_id, usage_date)
    remaining = max(value - used - outstanding, Decimal("0"))
    return {
        "limit_usd": str(value),
        "used_usd": str(used),
        "reserved_usd": str(outstanding),
        "remaining_usd": str(remaining),
        "blocked": used + outstanding >= value,
    }


def _json_default(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return repr(value)


def _response_tokens(response: Any, name: str) -> int | None:
    value = getattr(response, name, None)
    if value is None:
        return None
    try:
        value = int(value)
    except (TypeError, ValueError):
        return None
    if value < 0:
        return None
    return value


async def _totals(session: Any, tenant_id: UUID, usage_date: date) -> tuple[Decimal, Decimal]:
    outstanding = await session.scalar(
        select(func.coalesce(func.sum(EvalBudgetReservation.reserved_cost_usd), 0)).where(
            EvalBudgetReservation.tenant_id == tenant_id,
            EvalBudgetReservation.usage_date == usage_date,
            EvalBudgetReservation.settled_cost_usd.is_(None),
        )
    )
    used = await session.scalar(
        select(func.coalesce(func.sum(EvalBudgetReservation.settled_cost_usd), 0)).where(
            EvalBudgetReservation.tenant_id == tenant_id,
            EvalBudgetReservation.usage_date == usage_date,
            EvalBudgetReservation.settled_cost_usd.is_not(None),
        )
    )
    return Decimal(str(used or 0)), Decimal(str(outstanding or 0))


async def _lock_budget_day(session: Any, tenant_id: UUID, usage_date: date) -> None:
    bind = session.get_bind()
    if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
            {"lock_key": f"vayca-evaluation-budget:{tenant_id}:{usage_date.isoformat()}"},
        )


# Compatibility names for callers that use the shorter budget terminology.
EvalBudgetExceeded = EvaluationBudgetExceeded


__all__ = [
    "EvalBudgetExceeded",
    "EvalBudgetReservation",
    "EvaluationBudgetError",
    "EvaluationBudgetExceeded",
    "EvaluationBudgetScope",
    "MAX_OUTPUT_TOKENS",
    "UnknownModelPrice",
    "budget_snapshot",
    "evaluation_budget_scope",
    "invoke_with_evaluation_budget",
    "is_paid_provider",
    "model_cost",
    "model_cost_status",
    "model_pricing",
    "request_input_utf8_bytes",
]
