"""Idempotent, side-effect-free action execution for the MVP."""

from __future__ import annotations

from vayca_agent.domain.actions import ProposedAction
from vayca_agent.domain.providers import ExecutionResult


class SimulatedActionExecutor:
    """Return the first result for each caller-provided idempotency key."""

    name = "simulated"

    def __init__(self) -> None:
        self.executions: dict[str, ExecutionResult] = {}

    async def execute(
        self,
        action: ProposedAction,
        *,
        idempotency_key: str,
    ) -> ExecutionResult:
        key = idempotency_key.strip()
        if not key:
            raise ValueError("idempotency key is required")
        existing = self.executions.get(key)
        if existing is not None:
            return existing
        result = ExecutionResult(
            accepted=True,
            status="simulated",
            result={"action_type": action.action_type.value, "simulated": True},
        )
        self.executions[key] = result
        return result


SimulatedExecutor = SimulatedActionExecutor
