"""Small repo-native runner for isolated VAYCA Lab experiments."""

from __future__ import annotations

import asyncio
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any, Literal
from uuid import uuid4

from .agent import AgentRunSkipped, run_vayca_replanner
from .client import IsolatedMcpEnvironment
from .evaluation import EvaluationResult, evaluate_proposal, parse_proposal
from .models import GeneratedCaseConfig, LabProposal, RunRecord, Scenario
from .scenario import FixtureValidationError, generate_cases, validate_scenario, write_bundle
from .trace import TraceRecorder, json_safe

RunMode = Literal["offline", "scripted", "real"]


@dataclass(frozen=True, slots=True)
class RunResult:
    record: RunRecord
    proposal: Any | None
    evaluation: EvaluationResult | dict[str, Any]
    output_dir: Path


@dataclass(frozen=True, slots=True)
class BatchResult:
    output_dir: Path
    manifest: dict[str, Any]
    summary: dict[str, Any]
    runs: list[RunResult]


def _json_value(value: Any) -> Any:
    return json_safe(value)


def _write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(_json_value(value), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _code_revision() -> str:
    source_path = Path(__file__).resolve()
    repo_root = next(
        (parent for parent in source_path.parents if (parent / ".git").exists()),
        None,
    )
    if repo_root is None:
        return "unavailable"
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unavailable"
    return result.stdout.strip() or "unavailable"


def _default_output(case_id: str, run_id: str) -> Path:
    return Path("lab") / "runs" / f"{case_id}-{run_id[:8]}"


def _proposal_artifact(proposal: Any | None, error: str | None = None) -> dict[str, Any]:
    if proposal is None:
        return {"status": "unavailable", "error": error}
    parsed = parse_proposal(proposal)
    if parsed.proposal is not None:
        return {"status": "valid", "proposal": parsed.proposal}
    return {
        "status": "invalid",
        "raw_output": parsed.raw_output,
        "parse_error": parsed.parse_error,
    }


def _planner_output_from_trace(trace: TraceRecorder) -> tuple[bool, Any | None]:
    for event in reversed(trace.events):
        if event.get("kind") == "agent.production_replanner" and "proposal" in event:
            return True, event["proposal"]
    return False, None


def _report(
    scenario: Scenario,
    record: RunRecord,
    proposal: Any | None,
    evaluation: EvaluationResult | dict[str, Any],
) -> str:
    lines = [
        "# VAYCA Lab run",
        "",
        f"- Case: `{scenario.case_id}`",
        f"- Family: `{scenario.family_id}`",
        f"- Mode: `{record.mode}`",
        f"- Execution scope: `{record.execution_scope}`",
        f"- Run status: **{record.status}**",
        f"- Harness completed: **{record.harness_completed}**",
        f"- Candidate passed: **{record.evaluation_passed}**",
        f"- Tool calls: `{record.tool_call_count}`; model calls: `{record.model_call_count}`",
        f"- Latency: `{record.latency_ms} ms`",
        "",
        "## Proposal",
        "",
    ]
    if isinstance(proposal, LabProposal):
        lines.extend(
            [
                f"- Conflict: `{proposal.conflict_status}`",
                f"- Resolution: `{proposal.resolution}`",
                f"- Infeasible items: `{', '.join(proposal.infeasible_item_ids) or 'none'}`",
                "- Removed from proposed schedule: "
                f"`{', '.join(proposal.removed_from_schedule_ids) or 'none'}`",
                f"- Unverified information: {'; '.join(proposal.unverified_information) or 'none'}",
                "",
                "### Proposed itinerary differences",
                "",
            ]
        )
        if proposal.proposed_items:
            for item in proposal.proposed_items:
                lines.append(
                    f"- Propose `{item.item_id}` from `{item.start_at.isoformat()}` to "
                    f"`{item.end_at.isoformat()}` "
                    f"(`{item.action_status}`, `{item.booking_status}`)."
                )
        else:
            lines.append("- No replacement item proposed; existing bookings remain untouched.")
        lines.extend(
            [
                "",
                "### Protected commitments",
                "",
            ]
        )
        for commitment in proposal.protected_commitments:
            lines.append(
                f"- `{commitment.item_id}` at {commitment.venue}, "
                f"`{commitment.start_at.isoformat()}`, "
                f"booking `{commitment.booking_status}`, action `{commitment.action_status}`."
            )
        lines.extend(["", f"> {proposal.assistant_message}"])
    else:
        lines.append(
            f"- No valid structured proposal was produced: `{record.error or 'unknown error'}`"
        )

    lines.extend(["", "## Evaluation", ""])
    if isinstance(evaluation, EvaluationResult):
        lines.append(f"- Evaluator status: **{evaluation.status}**")
        lines.append(f"- Overall result: **{evaluation.passed}**")
        lines.append("")
        for finding in evaluation.findings:
            lines.append(f"- `{finding.check_id}`: **{finding.status}** — {finding.message}")
    else:
        lines.append(f"- Evaluation unavailable: `{evaluation.get('reason', record.error)}`")
    lines.extend(
        [
            "",
            "This run checks the controlled timing, protected dinner, authorization, evidence, "
            "usefulness, and data-isolation conditions represented by this fixture. It is not a "
            "measure of general replanning quality.",
        ]
    )
    return "\n".join(lines) + "\n"


async def run_case(
    scenario: Scenario,
    *,
    expectations: Any | None = None,
    mode: RunMode = "offline",
    model: str | None = None,
    scripted_proposal: Any | None = None,
    output_dir: Path | None = None,
    wall_clock_seconds: float = 60.0,
    mcp_timeout_seconds: float = 10.0,
    max_tool_calls: int = 20,
) -> RunResult:
    """Run one validated case and always persist the observable artifacts."""

    if mode not in {"offline", "scripted", "real"}:
        raise ValueError(f"unsupported lab mode: {mode}")
    run_id = str(uuid4())
    destination = output_dir or _default_output(scenario.case_id, run_id)
    destination.mkdir(parents=True, exist_ok=True)
    trace = TraceRecorder()
    started = monotonic()
    proposal: Any | None = None
    planner_output: Any | None = None
    evaluation: EvaluationResult | dict[str, Any] = {"status": "not_started"}
    error: str | None = None
    status: Literal[
        "completed", "failed", "skipped", "timeout", "interrupted", "invalid_fixture"
    ] = "failed"
    harness_completed = False
    model_configuration: dict[str, Any] = {
        "selected": model if mode == "real" else None,
        "secrets_recorded": False,
    }
    environment = IsolatedMcpEnvironment(
        scenario,
        run_id=run_id,
        trace=trace,
        timeout_seconds=mcp_timeout_seconds,
        max_tool_calls=max_tool_calls,
    )
    trace.record(
        "run.started",
        run_id=run_id,
        case_id=scenario.case_id,
        mode=mode,
        execution_scope=(
            "planner_evaluation_with_model_selection" if mode == "real" else "planner_evaluation"
        ),
        wall_clock_seconds=wall_clock_seconds,
        max_tool_calls=max_tool_calls,
    )

    async def execute() -> None:
        nonlocal proposal, planner_output, evaluation, status, error
        nonlocal harness_completed, model_configuration
        if mode == "real" and not model:
            raise AgentRunSkipped("real mode requires --model provider:model")
        async with environment:
            harness_completed = True
            agent_run = await run_vayca_replanner(
                scenario,
                environment,
                trace,
                real_model=model if mode == "real" else None,
            )
            planner_output = agent_run.planner_output
            proposal = scripted_proposal if scripted_proposal is not None else agent_run.proposal
            if scripted_proposal is not None:
                trace.record("agent.scripted_output", output=json_safe(scripted_proposal))
            if agent_run.model:
                model_configuration.update(agent_run.model)
            evaluation = evaluate_proposal(scenario, proposal, trace.events)
            status = "completed"

    try:
        validate_scenario(scenario, expectations)
    except FixtureValidationError as exc:
        error = str(exc)
        status = "invalid_fixture"
        evaluation = {"status": "invalid_fixture", "reason": error, "passed": False}
    else:
        try:
            await asyncio.wait_for(execute(), timeout=wall_clock_seconds)
        except AgentRunSkipped as exc:
            error = str(exc)
            status = "skipped"
            evaluation = {"status": "skipped", "reason": error, "passed": False}
        except TimeoutError:
            error = f"run exceeded wall-clock limit of {wall_clock_seconds:g} seconds"
            status = "timeout"
            evaluation = {"status": "timeout", "reason": error, "passed": False}
        except asyncio.CancelledError:
            error = "run was interrupted"
            status = "interrupted"
            evaluation = {"status": "interrupted", "reason": error, "passed": False}
        except Exception as exc:  # preserve a failed run as an artifact instead of hiding it
            error = f"{type(exc).__name__}: {exc}"
            status = "failed"
            evaluation = {"status": "failed", "reason": error, "passed": False}

    planner_output_found, traced_planner_output = _planner_output_from_trace(trace)
    if planner_output is None and planner_output_found:
        planner_output = traced_planner_output
    latency_ms = round((monotonic() - started) * 1000)
    evaluation_passed = evaluation.passed if isinstance(evaluation, EvaluationResult) else None
    trace.record(
        "run.completed",
        status=status,
        harness_completed=harness_completed,
        evaluation_passed=evaluation_passed,
        error=error,
    )
    record = RunRecord(
        schema="vayca-lab-run.v1",
        run_id=run_id,
        case_id=scenario.case_id,
        family_id=scenario.family_id,
        fixture_reference=scenario.fixture_reference,
        source=scenario.source,
        scenario_version=scenario.scenario_version,
        mode=mode,
        status=status,
        harness_completed=harness_completed,
        agent_passed=evaluation_passed,
        evaluation_passed=evaluation_passed,
        code_revision=_code_revision(),
        model_configuration=model_configuration,
        execution_scope=(
            "planner_evaluation_with_model_selection" if mode == "real" else "planner_evaluation"
        ),
        generator=scenario.generator,
        tool_call_count=sum(event.get("kind") == "tool.call" for event in trace.events),
        model_call_count=sum(event.get("kind") == "model.request" for event in trace.events),
        latency_ms=latency_ms,
        artifacts={
            "run": "run.json",
            "trace": "trace.jsonl",
            "planner_output": "planner_output.json",
            "proposal": "proposal.json",
            "evaluation": "evaluation.json",
            "report": "report.md",
        },
        error=error,
    )
    _write_json(destination / "run.json", record)
    with (destination / "trace.jsonl").open("w", encoding="utf-8") as handle:
        for event in trace.events:
            handle.write(json.dumps(_json_value(event), sort_keys=True) + "\n")
    _write_json(
        destination / "planner_output.json",
        planner_output
        if planner_output_found or planner_output is not None
        else {"status": "unavailable", "error": error},
    )
    _write_json(destination / "proposal.json", _proposal_artifact(proposal, error))
    _write_json(destination / "evaluation.json", evaluation)
    (destination / "report.md").write_text(
        _report(scenario, record, proposal, evaluation), encoding="utf-8"
    )
    return RunResult(record, proposal, evaluation, destination)


def write_generated_batch(config: GeneratedCaseConfig, output_dir: Path) -> dict[str, Any]:
    """Persist generated fixtures and evaluator-only expectations without running them."""

    bundles = generate_cases(config)
    output_dir.mkdir(parents=True, exist_ok=True)
    fixtures_dir = output_dir / "fixtures"
    expectations_dir = output_dir / "expectations"
    _write_json(
        output_dir / "generator.json",
        {
            "schema": "vayca-lab-generator-run.v1",
            "version": bundles[0].scenario.generator.version if bundles else "none",
            "config": config,
        },
    )
    cases: list[dict[str, Any]] = []
    for bundle in bundles:
        fixture_path = fixtures_dir / f"{bundle.scenario.case_id}.json"
        expectation_path = expectations_dir / f"{bundle.scenario.case_id}.json"
        write_bundle(bundle, fixture_path, expectation_path)
        cases.append(
            {
                "case_id": bundle.scenario.case_id,
                "family_id": bundle.scenario.family_id,
                "fixture": str(fixture_path.relative_to(output_dir)),
                "expectations": str(expectation_path.relative_to(output_dir)),
            }
        )
    manifest = {"schema": "vayca-lab-batch-manifest.v1", "cases": cases}
    _write_json(output_dir / "manifest.json", manifest)
    return manifest


async def run_batch(
    config: GeneratedCaseConfig,
    *,
    mode: RunMode = "offline",
    model: str | None = None,
    output_dir: Path = Path("lab") / "batches" / "latest",
    wall_clock_seconds: float = 60.0,
) -> BatchResult:
    bundles = generate_cases(config)
    manifest = write_generated_batch(config, output_dir)
    runs: list[RunResult] = []
    for bundle in bundles:
        result = await run_case(
            bundle.scenario,
            expectations=bundle.expectations,
            mode=mode,
            model=model,
            output_dir=output_dir / "runs" / bundle.scenario.case_id,
            wall_clock_seconds=wall_clock_seconds,
        )
        runs.append(result)
    for case, run in zip(manifest["cases"], runs, strict=True):
        case["run"] = str(run.output_dir.relative_to(output_dir))
    _write_json(output_dir / "manifest.json", manifest)

    counts = {"cases": len(runs), "harness_completed": 0, "passed": 0, "failed": 0, "skipped": 0}
    status_counts: dict[str, int] = {}
    for result in runs:
        status_counts[result.record.status] = status_counts.get(result.record.status, 0) + 1
        counts["harness_completed"] += int(result.record.harness_completed)
        if result.record.status == "skipped":
            counts["skipped"] += 1
        elif result.record.evaluation_passed:
            counts["passed"] += 1
        else:
            counts["failed"] += 1
    summary = {
        "schema": "vayca-lab-batch-summary.v1",
        "seed": config.seed,
        "generator_version": bundles[0].scenario.generator.version if bundles else "none",
        "mode": mode,
        "counts": counts,
        "status_counts": status_counts,
        "family_ids": sorted({bundle.scenario.family_id for bundle in bundles}),
    }
    _write_json(output_dir / "summary.json", summary)
    report_lines = [
        "# VAYCA Lab batch",
        "",
        f"Seed: `{config.seed}`; mode: `{mode}`; cases: `{len(runs)}`.",
        "",
        "| Case | Status | Harness | Candidate | Findings | Report |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for result in runs:
        failed_checks = "-"
        if isinstance(result.evaluation, EvaluationResult):
            failed_checks = (
                ", ".join(
                    finding.check_id
                    for finding in result.evaluation.findings
                    if finding.status != "passed"
                )
                or "none"
            )
        report_lines.append(
            f"| `{result.record.case_id}` | `{result.record.status}` | "
            f"`{result.record.harness_completed}` | `{result.record.evaluation_passed}` | "
            f"`{failed_checks}` | "
            f"[`report.md`](runs/{result.record.case_id}/report.md) |"
        )
    report_lines.extend(
        [
            "",
            f"Summary: `{json.dumps(counts, sort_keys=True)}`.",
            "",
            "Cases are variations of one root scenario family and are not independent evidence "
            "of generalization.",
        ]
    )
    (output_dir / "report.md").write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    return BatchResult(output_dir, manifest, summary, runs)


__all__ = ["BatchResult", "RunResult", "run_batch", "run_case", "write_generated_batch"]
