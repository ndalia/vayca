"""Replay Agent Lab conversations through the durable inbox in a fresh session."""

from __future__ import annotations

from collections.abc import Iterable
from time import monotonic
from typing import Any
from uuid import UUID

from .framework import EvalCase, EvalReport, evaluate_case


async def replay_case(runtime: Any, case: EvalCase, *, mode: str = "mock") -> dict[str, Any]:
    """Replay user turns and return evaluation plus safe runtime metrics."""

    from vayca_agent.services.agent_lab import LAB_TENANT_ID, AgentLab
    from vayca_agent.services.inbox import process

    started = monotonic()
    lab = AgentLab(runtime)
    session = await lab.create_session(mode)
    session_id = UUID(session["session_id"])
    for message in case.conversation:
        if message.get("role") != "user":
            continue
        queued = await lab.send_message(session_id, str(message.get("text") or ""))
        await process(runtime, LAB_TENANT_ID, UUID(str(queued["work_id"])))
    view = await lab.view(session_id)
    run_ids = [str(run["run_id"]) for run in view["runs"]]
    observed = {
        "conversation": view["transcript"],
        "final_state": view["final_state"],
        "approval_outcomes": view["approval_outcomes"],
        "runs": view["runs"],
    }
    try:
        report: EvalReport = evaluate_case(case, observed)
        report_data = report.as_dict()
        failure_category = next((str(issue["category"]) for issue in report_data["issues"]), None)
    except ValueError as exc:
        report_data = {
            "case_id": case.case_id,
            "eval_version": case.eval_version,
            "passed": False,
            "overall_score": 0.0,
            "checks": [],
            "issues": [
                {
                    "rule_id": "review_required",
                    "category": "context_failure",
                    "message": str(exc),
                    "evidence": {},
                }
            ],
        }
        failure_category = "context_failure"
    tokens = {
        "input": sum(int(run["tokens"]["input"]) for run in view["runs"]),
        "output": sum(int(run["tokens"]["output"]) for run in view["runs"]),
        "cached": sum(int(run["tokens"]["cached"]) for run in view["runs"]),
    }
    cost = sum((float(run["estimated_cost"]) for run in view["runs"]), 0.0)
    return {
        **report_data,
        "failure_category": failure_category,
        "source_run_id": run_ids[-1] if run_ids else None,
        "replay_run_ids": run_ids,
        "provider_dependent": mode == "live",
        "latency_ms": round((monotonic() - started) * 1000),
        "token_usage": tokens,
        "estimated_cost": cost,
        "session_id": str(session_id),
    }


async def replay_cases(
    runtime: Any, cases: Iterable[EvalCase], *, mode: str = "mock"
) -> list[dict[str, Any]]:
    return [await replay_case(runtime, case, mode=mode) for case in cases]
