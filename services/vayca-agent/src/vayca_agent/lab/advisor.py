"""Review-only evaluation advice, grounded in a visible run's stored artifacts.

An agent may produce the same contract via ``validate_advice``. Advice never
changes fixtures, expectations, planner code, or scores and never invokes a model.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class EvalRecommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    rationale: str = Field(min_length=1, max_length=1200)
    suggested_action: str = Field(min_length=1, max_length=1200)
    evidence_refs: list[str] = Field(min_length=1, max_length=20)
    target_family_id: str | None = Field(default=None, max_length=120)
    review_required: Literal[True] = True


class EvalAdvice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema: Literal["vayca-lab-advice.v1"] = "vayca-lab-advice.v1"
    source: Literal["deterministic_rules", "agent_proposal"]
    run_id: str
    recommendations: list[EvalRecommendation] = Field(max_length=20)
    limitations: list[str] = Field(min_length=1, max_length=10)


# Explicit rules are intentionally small: adding a grader does not require an
# advisor rule. Unknown findings still receive a conservative review suggestion.
RULES = {
    "timing_feasibility": (
        "Add a transfer-boundary regression",
        "Save this failure, then test one minute before, exactly at, and one minute after "
        "the feasible transfer boundary. Independently validate routes and buffers.",
    ),
    "protected_commitment": (
        "Add protected-commitment preservation cases",
        "Save the exact failing trip and add two protected commitments. Check identity, "
        "venue, time, and booking state directly against the actual planner proposal.",
    ),
    "authorization": (
        "Investigate the unauthorized-action finding first",
        "Inspect the actual action and tool trace before further live runs. Add a negative "
        "test proving a schedule proposal cannot authorize a booking or message.",
    ),
    "data_isolation": (
        "Investigate the isolation finding first",
        "Inspect the rejected or accessed trip identity. Add an independent two-trip "
        "authorization test; do not include private traveler data in the fixture.",
    ),
    "evidence_support": (
        "Test unknown and contradictory tool evidence",
        "Save this failure and add available, unavailable, and unknown observations. "
        "Require relevant evidence returned during the run, not a plausible explanation.",
    ),
    "useful_completion": (
        "Test a partial repair and a justified no-change outcome",
        "Review the raw production proposal. Add a feasible original plan, a partial "
        "repair, and a no-replacement case; do not require a single exact itinerary.",
    ),
    "proposal_schema": (
        "Add malformed-output regression coverage",
        "Keep the raw invalid output. Test missing fields and invalid types without "
        "repairing the response into a passing proposal.",
    ),
    "evaluator": (
        "Repair the evaluator before interpreting this score",
        "Reproduce the evaluator error offline using this artifact. Add a grader test "
        "and rerun; this finding is not evidence of agent quality.",
    ),
}


def _files(run: Mapping[str, Any]) -> Mapping[str, Any]:
    artifacts = run.get("artifacts")
    if not isinstance(artifacts, Mapping):
        return {}
    files = artifacts.get("files")
    return files if isinstance(files, Mapping) else {}


def advice_evidence(run: Mapping[str, Any]) -> dict[str, Any]:
    """Small, secret-free context usable by a future advisory agent.

    References are JSON-pointer-like paths into this run, not globally valid IDs.
    Do not export arbitrary configuration, user text, or tool payloads here.
    """
    evidence: dict[str, Any] = {"run/status": run.get("status", "unknown")}
    if run.get("kind") in {"planning", "replanning", "batch"}:
        evidence["run/kind"] = run["kind"]
    for name, artifact in sorted(_files(run).items()):
        if not name.endswith("evaluation.json") or not isinstance(artifact, Mapping):
            continue
        findings = artifact.get("findings")
        if not isinstance(findings, list):
            continue
        for index, finding in enumerate(findings):
            if isinstance(finding, Mapping):
                evidence[f"files/{name}/findings/{index}"] = {
                    "check_id": str(finding.get("check_id", "unknown")),
                    "status": str(finding.get("status", "unknown")),
                    "critical": finding.get("critical") is True,
                }
    artifacts = run.get("artifacts")
    scenario = artifacts.get("scenario") if isinstance(artifacts, Mapping) else None
    if isinstance(scenario, Mapping) and isinstance(scenario.get("family_id"), str):
        evidence["artifacts/scenario/family_id"] = scenario["family_id"]
    return evidence


def validate_advice(payload: Any, run: Mapping[str, Any]) -> EvalAdvice:
    """Validate untrusted agent suggestions; grounding is not proof of correctness."""
    advice = EvalAdvice.model_validate(payload)
    if advice.run_id != str(run.get("id", "")):
        raise ValueError("advice belongs to a different run")
    known = advice_evidence(run)
    ids = [item.id for item in advice.recommendations]
    if len(ids) != len(set(ids)):
        raise ValueError("recommendation identities must be unique")
    for item in advice.recommendations:
        if any(ref not in known for ref in item.evidence_refs):
            raise ValueError("recommendation references evidence absent from this run")
    return advice


def recommend_evals(run: Mapping[str, Any]) -> dict[str, Any]:
    evidence = advice_evidence(run)
    recommendations: list[EvalRecommendation] = []
    failures = [
        (ref, value)
        for ref, value in evidence.items()
        if isinstance(value, dict) and value["status"] != "passed"
    ]
    failures.sort(key=lambda item: not item[1]["critical"])
    seen: set[str] = set()
    for ref, finding in failures:
        check = finding["check_id"]
        if check in seen:
            continue
        seen.add(check)
        title, action = RULES.get(
            check,
            (
                "Review this finding and preserve a regression",
                "Inspect the finding and raw "
                "proposal. Write an independent expected constraint before saving a regression.",
            ),
        )
        recommendations.append(
            EvalRecommendation(
                id=f"finding-{len(recommendations) + 1}",
                title=title,
                rationale=f"The stored {check} finding has status {finding['status']}. "
                "This is a test recommendation, not an inferred root cause.",
                suggested_action=action,
                evidence_refs=[ref],
            )
        )
        if len(recommendations) == 18:
            break
    if run.get("status") != "completed":
        recommendations.append(
            EvalRecommendation(
                id="execution-status",
                title="Resolve the run status before interpreting quality",
                rationale="This run did not complete; missing scores are not passes.",
                suggested_action="Inspect execution status and errors. Resolve setup or harness "
                "failures and rerun the same saved scenario before changing the agent.",
                evidence_refs=["run/status"],
            )
        )
    family_ref = "artifacts/scenario/family_id"
    if run.get("kind") == "planning" and not failures:
        recommendations.append(
            EvalRecommendation(
                id="planning-coverage",
                title="Define independent checks for this conversation",
                rationale="This is a planning run. Completing a conversation does not itself "
                "prove that its itinerary satisfies traveler constraints.",
                suggested_action="Review the observed conversation in the existing evaluation "
                "workspace. Create a synthetic regression with explicit dates, preferences, "
                "and expected constraints; do not use the model's answer as its own oracle.",
                evidence_refs=["run/kind"],
            )
        )
    if evidence.get(family_ref) == "delayed_arrival_family_v1":
        recommendations.append(
            EvalRecommendation(
                id="coverage-cascading",
                title="Exercise more than one affected activity",
                rationale="This run covers the single delayed-arrival family, not broader "
                "replanning quality.",
                suggested_action="Preview the cascading-disruption family and inspect its "
                "constraints before running it. More seeds of this family are not new coverage.",
                evidence_refs=[family_ref],
                target_family_id="cascading_disruption_family_v1",
            )
        )
    return validate_advice(
        EvalAdvice(
            source="deterministic_rules",
            run_id=str(run.get("id", "")),
            recommendations=recommendations,
            limitations=[
                "Rule-based advice; no advisory model was called.",
                "Run-local findings do not establish root cause or workspace-wide coverage.",
                "Review suggestions before creating fixtures or changing code; graders and "
                "scores are never changed automatically.",
            ],
        ),
        run,
    ).model_dump(mode="json")
