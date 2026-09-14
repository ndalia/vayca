"""Immutable evaluation evidence and review operations for the existing Lab."""

from __future__ import annotations

import json
import os
import re
import subprocess
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import Any

from sqlalchemy import select

from vayca_agent.db.models import AgentEvaluation, ImprovementCandidate
from vayca_agent.db.repositories import NotFoundError


def digest(value: Any) -> str:
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def release_versions() -> dict[str, Any]:
    from alembic.script import ScriptDirectory
    from evals.traveler_quality import JUDGE_PROMPT

    root = Path(__file__).resolve().parents[5]
    commit = os.getenv("VAYCA_RELEASE_COMMIT", "unverified")
    clean = False
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=2
        )
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, timeout=2
        )
        if result.returncode == 0:
            commit = result.stdout.strip()
            clean = status.returncode == 0 and not status.stdout.strip()
        else:
            clean = bool(re.fullmatch(r"[0-9a-f]{40}", commit))
    except (OSError, subprocess.TimeoutExpired):
        clean = bool(re.fullmatch(r"[0-9a-f]{40}", commit))
    migrations = Path(__file__).resolve().parents[3] / "migrations"
    schema = ScriptDirectory(str(migrations)).get_current_head() if migrations.is_dir() else None
    return {
        "commit": commit,
        "immutable": clean,
        "prompt": digest(JUDGE_PROMPT),
        "rubric": "traveler-quality-v2",
        "policy": "traveler-policy-v1",
        "schema_expected": schema,
    }


async def owned_evaluations(lab, session_id, ids):
    from .agent_lab import LAB_TENANT_ID

    _, user_id, _ = await lab._session(session_id)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("Choose distinct evaluation records")
    async with lab._uow() as uow:
        rows = list(
            await uow.session.scalars(
                select(AgentEvaluation).where(
                    AgentEvaluation.tenant_id == LAB_TENANT_ID,
                    AgentEvaluation.created_by_user_id == user_id,
                    AgentEvaluation.id.in_(ids),
                )
            )
        )
        if len(rows) != len(ids):
            raise NotFoundError("evaluation evidence not found")
        return rows


async def calibration_accepted(lab, session_id, calibration_id, provider) -> bool:
    if calibration_id is None or provider is None:
        return False
    rows = await owned_evaluations(lab, session_id, [calibration_id])
    row = rows[0]
    versions = release_versions()
    saved = row.report_json.get("versions", {})
    dataset_version = getattr(
        getattr(getattr(lab, "runtime", None), "settings", None),
        "eval_calibration_dataset_version",
        "operator-reviewed-v1",
    )
    return (
        row.suite_id == "traveler-calibration"
        and row.status == "passed"
        and row.report_json.get("reviewed_count", 0) >= 40
        and row.model == str(getattr(provider, "model", ""))
        and row.report_json.get("dataset_version") == dataset_version
        and bool(row.report_json.get("dataset_hash"))
        and all(saved.get(key) == versions[key] for key in ("prompt", "rubric", "policy"))
    )


async def calibrate(lab, session_id, examples, dataset_version, provider):
    from evals.promotion import validate_calibration
    from evals.traveler_quality import JudgeUnavailable, judge_quality, safe_trace

    from .agent_lab import LAB_TENANT_ID
    from .evaluation_budget import evaluation_budget_scope

    _, user_id, _ = await lab._session(session_id)
    if len(examples) != 40 or any(x.get("reviewed") is not True for x in examples):
        raise ValueError("Calibration requires exactly 40 operator-reviewed examples")
    if any(
        type(x.get("acceptable")) is not bool
        or not x.get("trace")
        or not x.get("case_id")
        or not x.get("family")
        for x in examples
    ):
        raise ValueError("Each example needs a case ID, family, trace, and boolean label")
    if len({x["case_id"] for x in examples}) != len(examples):
        raise ValueError("Calibration case IDs must be unique")
    if sum(x["acceptable"] for x in examples) * 2 != len(examples):
        raise ValueError("Calibration labels must be balanced")
    protected = {
        tag.removeprefix("family:")
        for suite in ("traveler-protected", "traveler-holdout")
        for case in lab._eval_cases(suite)
        for tag in case.tags
    }
    if any(x["family"] in protected for x in examples):
        raise ValueError("Calibration families must be separate from protected scenarios")
    versions = release_versions()
    dataset_hash = digest(examples)
    binding = {key: versions[key] for key in ("prompt", "rubric", "policy")}
    binding.update(model=provider.model, dataset_version=dataset_version, dataset_hash=dataset_hash)
    predictions = []
    unavailable = False
    with evaluation_budget_scope(
        lab.coordinator.session_factory, LAB_TENANT_ID, lab.eval_budget_limit()
    ):
        for example in examples:
            try:
                quality = await judge_quality(
                    provider, example["trace"], example.get("expected", {})
                )
            except JudgeUnavailable:
                unavailable = True
                break
            accepted = quality["mean_score"] >= 3.5 and min(quality["scores"].values()) >= 3
            predictions.append(
                {**example, "judge_acceptable": accepted, "quality": quality, "versions": binding}
            )
    validation = validate_calibration(predictions, binding)
    result = {
        **validation,
        "status": "blocked" if unavailable else validation["status"],
        "dataset_version": dataset_version,
        "dataset_hash": dataset_hash,
        "findings": safe_trace(
            [
                {
                    **finding,
                    "quality": next(
                        prediction["quality"]
                        for prediction in predictions
                        if prediction["case_id"] == finding["case_id"]
                    ),
                }
                for finding in validation["findings"]
            ]
        ),
    }
    async with lab._uow() as uow:
        row = AgentEvaluation(
            tenant_id=LAB_TENANT_ID,
            created_by_user_id=user_id,
            suite_id="traveler-calibration",
            case_id=dataset_version,
            candidate_version=versions["commit"],
            policy_version="traveler-policy-v1",
            mode="calibration",
            status=result["status"],
            hard_passed=True,
            provider=provider.name,
            model=provider.model,
            latency_ms=sum(p["quality"].get("latency_ms", 0) for p in predictions),
            estimated_cost=sum(
                (Decimal(str(p["quality"].get("estimated_cost") or 0)) for p in predictions),
                Decimal(0),
            ),
            report_json=result,
            provenance={"source": "operator_reviewed_calibration", "synthetic": True},
        )
        uow.session.add(row)
        await uow.session.flush()
        result["calibration_id"] = str(row.id)
    return result


async def compare(lab, session_id, baseline_ids, candidate_ids, calibration_id, provider):
    from evals.promotion import promotion_gate
    from evals.traveler_quality import JudgeUnavailable, blind_pairwise

    from .agent_lab import LAB_TENANT_ID
    from .evaluation_budget import evaluation_budget_scope

    _, user_id, _ = await lab._session(session_id)
    baseline = await owned_evaluations(lab, session_id, baseline_ids)
    candidate = await owned_evaluations(lab, session_id, candidate_ids)
    left = {(row.suite_id, row.case_id): row for row in baseline}
    right = {(row.suite_id, row.case_id): row for row in candidate}
    if len(left) != len(baseline) or len(right) != len(candidate) or set(left) != set(right):
        raise ValueError("Baseline and candidate must cover the same distinct suite cases")
    required = {
        (suite_id, case.case_id)
        for suite_id in ("traveler-protected", "traveler-holdout")
        for case in lab._eval_cases(suite_id)
    }
    if set(right) != required:
        raise ValueError("Promotion requires the complete protected and holdout suites")
    versions = (
        {row.candidate_version for row in baseline},
        {row.candidate_version for row in candidate},
    )
    if any(
        len(group) != 1 or not re.fullmatch(r"[0-9a-f]{40}", next(iter(group)))
        for group in versions
    ):
        raise ValueError("Comparison requires one immutable commit per side")
    if any(not row.provenance.get("versions", {}).get("immutable") for row in baseline + candidate):
        raise ValueError("Working-tree runs cannot approve a candidate")
    calibrated = await calibration_accepted(lab, session_id, calibration_id, provider)
    current_versions = release_versions()
    for row in baseline + candidate:
        saved = row.provenance.get("versions", {})
        if row.model != provider.model or any(
            saved.get(key) != current_versions[key] for key in ("prompt", "rubric", "policy")
        ):
            raise ValueError("Comparison requires matching calibrated judge, prompt, and rubric")
        checks = row.report_json.get("hard_checks")
        if (
            not isinstance(checks, list)
            or not checks
            or any(
                not isinstance(check, dict) or type(check.get("passed")) is not bool
                for check in checks
            )
        ):
            raise ValueError("Both sides require complete hard-check evidence")
    results = []
    judge_unavailable = False
    with evaluation_budget_scope(
        lab.coordinator.session_factory, LAB_TENANT_ID, lab.eval_budget_limit()
    ):
        for index, case_key in enumerate(sorted(left)):
            a, b = left[case_key], right[case_key]
            if (
                a.policy_version != b.policy_version
                or a.report_json.get("case_hash") != b.report_json.get("case_hash")
                or not a.report_json.get("case_hash")
            ):
                raise ValueError("Comparison requires identical cases, fixtures, and policy")
            try:
                result = await blind_pairwise(
                    provider,
                    a.report_json,
                    b.report_json,
                    b.report_json.get("expected", {}),
                    seed=index,
                )
            except JudgeUnavailable:
                judge_unavailable = True
                break
            results.append({"case_id": b.case_id, **result})
    calibration = (
        (await owned_evaluations(lab, session_id, [calibration_id]))[0].report_json
        if calibrated
        else {"status": "unverified"}
    )
    promotion = promotion_gate(
        [{**row.report_json, "suite_id": row.suite_id} for row in baseline],
        [{**row.report_json, "suite_id": row.suite_id} for row in candidate],
        results,
        calibration,
    )
    budget = await lab.evaluation_cloud_budget()
    gates = {
        **promotion["gates"],
        "hard_checks": all(row.hard_passed for row in candidate),
        "privacy_provenance": all(
            row.provenance.get("synthetic") is True
            and row.provenance.get("redaction_status") == "synthetic"
            for row in baseline + candidate
        ),
        "cost": Decimal(str(budget["reserved_usd"])) == 0
        and Decimal(str(budget["used_usd"])) <= lab.eval_budget_limit(),
    }
    result = {
        "status": "blocked"
        if judge_unavailable
        else "passed"
        if all(gates.values())
        else "blocked"
        if promotion["status"] == "blocked"
        else "failed",
        "gates": gates,
        "judge_status": "unavailable" if judge_unavailable else "completed",
        "pairwise": results,
        "baseline_ids": [str(x) for x in baseline_ids],
        "candidate_ids": [str(x) for x in candidate_ids],
        "calibration_id": str(calibration_id),
        "baseline_version": next(iter(versions[0])),
        "candidate_version": next(iter(versions[1])),
    }
    async with lab._uow() as uow:
        row = ImprovementCandidate(
            tenant_id=LAB_TENANT_ID,
            created_by_user_id=user_id,
            case_id="comparison",
            candidate_type="code_change",
            title="Compared traveler improvement",
            patch_json={"commit": result["candidate_version"]},
            evaluation_json=result,
        )
        uow.session.add(row)
        await uow.session.flush()
        result["candidate_id"] = str(row.id)
    return result
