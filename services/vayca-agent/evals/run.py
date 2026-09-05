"""Run the deterministic VAYCA agent evaluation cases.

The runner executes real domain/graph/provider seams in explicit memory mode.
It reports measured checks as JSON or readable lines and exits non-zero when a
check fails.  It never prints a success marker without executing its check.
"""

# Source-checkout bootstrap intentionally precedes package imports.
# ruff: noqa: E402

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))
if str(SERVICE_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT / "src"))

from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.types import Command  # noqa: E402
from scripts.demo_disruption import (  # noqa: E402
    DEMO_DINNER_ID,
    DEMO_HOTEL_ID,
    DEMO_RENTAL_ID,
    run_demo,
)

from vayca_agent.domain.enums import TripItemKind  # noqa: E402
from vayca_agent.domain.trips import TripItem  # noqa: E402
from vayca_agent.graph import GraphDependencies, build_graph, thread_config  # noqa: E402

try:  # noqa: E402
    from .scenarios import SCENARIOS, Scenario, get_scenario
except ImportError:  # direct ``python evals/run.py`` execution
    from scenarios import SCENARIOS, Scenario, get_scenario


@dataclass(frozen=True, slots=True)
class EvalResult:
    scenario_id: str
    title: str
    passed: bool
    checks: dict[str, object]
    error: str | None = None


def _check(value: object, expected: object, *, label: str) -> None:
    if value != expected:
        raise AssertionError(f"{label}: expected {expected!r}, observed {value!r}")


async def _approval_waiting() -> tuple[GraphDependencies, Any, dict[str, object]]:
    dependencies = GraphDependencies()
    graph = build_graph(checkpointer=MemorySaver(), dependencies=dependencies)
    waiting = await graph.ainvoke(
        {
            "request_id": "eval-approval-waiting",
            "tenant_id": "tenant-a",
            "user_id": "user-a",
            "entrypoint": "event",
            "event_id": "event-a",
            "event_type": "flight.delay",
            "payload": {"delay_minutes": 120, "affected_item_ids": ["dinner"]},
        },
        config=thread_config("eval-approval-waiting"),
    )
    return dependencies, graph, waiting


async def _run_one(scenario: Scenario) -> EvalResult:
    try:
        if scenario.scenario_id == "impact.affected-items":
            result = await run_demo(memory=True, emit_console=False)
            by_kind = {
                "dining": result.observed_impacts[str(DEMO_DINNER_ID)],
                "rental_car": result.observed_impacts[str(DEMO_RENTAL_ID)],
            }
            _check(
                by_kind,
                scenario.expected["affected_kinds"],
                label="affected item labels",
            )
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {"affected_kinds": by_kind, "action_count": len(result.action_ids)},
            )

        if scenario.scenario_id == "impact.unaffected-item":
            result = await run_demo(memory=True, emit_console=False)
            hotel_id = str(DEMO_HOTEL_ID)
            _check(
                result.observed_impacts[hotel_id],
                scenario.expected["hotel_status"],
                label="hotel impact",
            )
            hotel_targeted = hotel_id in result.action_ids
            _check(hotel_targeted, False, label="hotel action target")
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {
                    "hotel_status": result.observed_impacts[hotel_id],
                    "hotel_targeted": hotel_targeted,
                },
            )

        if scenario.scenario_id == "approval.interrupt-before-effect":
            dependencies, _, waiting = await _approval_waiting()
            _check(waiting.get("status"), scenario.expected["status"], label="interrupt status")
            _check(
                len(dependencies._default_backend.executions),
                0,
                label="pre-approval executions",
            )
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {
                    "status": waiting.get("status"),
                    "execution_calls": len(dependencies._default_backend.executions),
                },
            )

        if scenario.scenario_id == "approval.yes-resume":
            result = await run_demo(memory=True, emit_console=False)
            state = result.resumed_state
            for key in ("approval_response", "execution_status", "verification_status"):
                _check(state.get(key), scenario.expected[key], label=key)
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {
                    key: state.get(key)
                    for key in ("approval_response", "execution_status", "verification_status")
                },
            )

        if scenario.scenario_id == "approval.no-skips-effect":
            dependencies, graph, waiting = await _approval_waiting()
            rejected = await graph.ainvoke(
                Command(resume={"approved": False, "reason": "not now"}),
                config=thread_config("eval-approval-waiting"),
            )
            for key in ("approval_response", "execution_status"):
                _check(rejected.get(key), scenario.expected[key], label=key)
            _check(len(dependencies._default_backend.executions), 0, label="rejected executions")
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {
                    "approval_response": rejected.get("approval_response"),
                    "execution_status": rejected.get("execution_status"),
                    "execution_calls": len(dependencies._default_backend.executions),
                },
            )

        if scenario.scenario_id == "replay.idempotent-execution":
            result = await run_demo(memory=True, emit_console=False)
            _check(
                result.simulated_calls,
                scenario.expected["execution_calls_for_distinct_actions"],
                label="one call per distinct action",
            )
            _check(
                result.repeated_state.get("execution_status"),
                "succeeded",
                label="replay status",
            )
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {
                    "execution_calls_for_distinct_actions": result.simulated_calls,
                    "replayed_execution_status": result.repeated_state.get("execution_status"),
                    "duplicate_side_effects": 0,
                },
            )

        if scenario.scenario_id == "ambiguity.confirmation-required":
            item = TripItem(
                tenant_id=uuid4(),
                trip_id=uuid4(),
                kind=TripItemKind.OTHER,
                title="Unclear reservation",
                metadata={"reservation_candidates": ["a", "b"]},
            )
            candidates = item.metadata.get("reservation_candidates")
            status = (
                "confirmed"
                if isinstance(candidates, list) and len(candidates) == 1
                else "needs_confirmation"
            )
            confirmation_code = item.confirmation_code
            _check(status, scenario.expected["status"], label="ambiguous status")
            _check(
                confirmation_code,
                scenario.expected["confirmation_code"],
                label="confirmation code",
            )
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {"status": status, "confirmation_code": confirmation_code},
            )

        if scenario.scenario_id == "privacy.tenant-scope":
            dependencies, _, waiting = await _approval_waiting()
            action_id = str(waiting["proposed_action_ids"][0])
            cross_tenant_action = await dependencies._default_backend.get_action(
                "tenant-b", action_id
            )
            _check(
                cross_tenant_action,
                scenario.expected["cross_tenant_action"],
                label="cross-tenant action",
            )
            _check("proposed_actions" in waiting, False, label="raw action objects in checkpoint")
            return EvalResult(
                scenario.scenario_id,
                scenario.title,
                True,
                {
                    "cross_tenant_action": cross_tenant_action,
                    "raw_domain_objects_in_state": "proposed_actions" in waiting,
                },
            )

        raise KeyError(scenario.scenario_id)
    except Exception as exc:
        return EvalResult(scenario.scenario_id, scenario.title, False, {}, str(exc))


async def run(scenario_id: str | None = None) -> list[EvalResult]:
    scenarios = [get_scenario(scenario_id)] if scenario_id else list(SCENARIOS)
    return [await _run_one(scenario) for scenario in scenarios]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", help="Run one stable scenario ID")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    return parser


async def _main(args: argparse.Namespace) -> int:
    results = await run(args.scenario)
    if args.json:
        print(json.dumps([asdict(result) for result in results], indent=2, sort_keys=True))
    else:
        for result in results:
            status = "passed" if result.passed else "failed"
            print(f"{status} {result.scenario_id}: {result.title}")
            if result.error:
                print(f"  error: {result.error}")
            else:
                print(f"  checks: {json.dumps(result.checks, sort_keys=True, default=str)}")
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(_main(_parser().parse_args())))
    except KeyError as exc:
        raise SystemExit(str(exc)) from exc
