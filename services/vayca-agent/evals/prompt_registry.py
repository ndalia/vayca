"""Append-only offline prompt records and conservative promotion evidence."""

import hashlib
import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class PromptRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt_id: str = Field(pattern=r"^[a-z0-9_-]+$")
    prompt_type: Literal["replan", "trip-generation"]
    version: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    text: str = Field(min_length=1, max_length=20000)
    parent_version: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    optimization_run: str | None = None
    train_score: float | None = Field(default=None, ge=0, le=1)
    validation_score: float | None = Field(default=None, ge=0, le=1)
    test_score: float | None = Field(default=None, ge=0, le=1)
    status: Literal["candidate", "validated", "production", "retired"] = "candidate"
    model: str
    metadata: dict[str, Any] = Field(default_factory=dict)


def save_prompt(directory: Path, prompt: PromptRecord) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{prompt.version}.json"
    # Exclusive create: even candidate versions are immutable audit records.
    with path.open("x") as stream:
        stream.write(prompt.model_dump_json(indent=2) + "\n")
    return path


def load_prompt(directory: Path, version: str) -> PromptRecord:
    import re

    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", version):
        raise ValueError("invalid prompt version")
    record = PromptRecord.model_validate_json((directory / f"{version}.json").read_text())
    if record.version != version:
        raise ValueError("prompt record version does not match its immutable filename")
    return record


def promotion_report(
    baseline: dict,
    candidate: dict,
    *,
    baseline_prompt: PromptRecord | None = None,
    candidate_prompt: PromptRecord | None = None,
) -> dict:
    """No runtime activation: missing dimensions fail closed and regressions are explicit."""
    higher = (
        "hard_constraint_pass_rate",
        "change_satisfaction",
        "preservation_rate",
        "invalidated_decision_recall",
        "preference_fit",
        "groundedness",
    )
    lower = ("collateral_change_rate", "latency_ms", "estimated_cost")
    regressions = []
    if baseline_prompt is None or candidate_prompt is None:
        regressions.append("missing immutable prompt records")
    else:
        if (
            candidate_prompt.status not in {"candidate", "validated"}
            or baseline_prompt.status == "retired"
            or candidate_prompt.prompt_type != baseline_prompt.prompt_type
            or candidate_prompt.version == baseline_prompt.version
            or candidate_prompt.parent_version != baseline_prompt.version
            or candidate_prompt.prompt_id != baseline_prompt.prompt_id
            or candidate_prompt.model != baseline_prompt.model
        ):
            regressions.append("candidate lineage/model mismatch")
        for report, prompt in ((baseline, baseline_prompt), (candidate, candidate_prompt)):
            if (
                report.get("prompt_version") != prompt.version
                or report.get("model") != prompt.model
                or report.get("prompt_sha256") != hashlib.sha256(prompt.text.encode()).hexdigest()
            ):
                regressions.append("benchmark does not bind the immutable prompt")
        if (
            not candidate_prompt.optimization_run
            or candidate.get("optimization_run") != candidate_prompt.optimization_run
        ):
            regressions.append("candidate optimization provenance missing or mismatched")
    if baseline.get("split") != "validation" or candidate.get("split") != "validation":
        regressions.append("promotion requires validation evidence, never training or final test")
    if not baseline.get("dataset_hash") or baseline.get("dataset_hash") != candidate.get(
        "dataset_hash"
    ):
        regressions.append("benchmark dataset differs or is unidentified")
    for metric in (*higher, *lower):
        a, b = baseline.get(metric), candidate.get(metric)
        if (
            not isinstance(a, (int, float))
            or isinstance(a, bool)
            or not isinstance(b, (int, float))
            or isinstance(b, bool)
            or not math.isfinite(a)
            or not math.isfinite(b)
        ):
            regressions.append(f"missing evidence: {metric}")
        elif (
            (metric in higher and not (0 <= a <= 1 and 0 <= b <= 1))
            or (metric in lower and (a < 0 or b < 0))
            or (metric == "collateral_change_rate" and (a > 1 or b > 1))
        ):
            regressions.append(f"invalid metric range: {metric}")
        elif (metric in higher and b < a) or (metric in lower and b > a):
            regressions.append(f"regression: {metric} ({a} -> {b})")
    if candidate.get("hard_constraint_pass_rate") != 1:
        regressions.append("candidate has hard constraint failures")
    if (
        type(candidate.get("score")) not in {int, float}
        or type(baseline.get("score")) not in {int, float}
        or not math.isfinite(candidate["score"])
        or not math.isfinite(baseline["score"])
        or not (0 <= baseline["score"] < candidate["score"] <= 1)
    ):
        regressions.append("no aggregate improvement")
    return {
        "eligible_for_review": not regressions,
        "regressions": regressions,
        "activated": False,
        "reason": "Explicit review and runtime integration required.",
    }


BASELINE_REPLAN = """Interpret the traveler's latest change as a bounded ReplanIntent JSON object.
Use only fields from the supplied schema. Set raw to the original user message.
Preserve completed, in-progress, booked and fixed commitments. Distinguish explicit
constraints from preferences, and change only dependencies affected by the request.
Do not invent venues, opening hours, routes, prices, bookings, or dates. Identify
fatigue, low walking tolerance, requested dinner cuisine and explicit preservation.
Unsupported changes must not be represented as a successful repair."""


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["show"])
    parser.add_argument("version")
    parser.add_argument("--registry", type=Path, default=Path("evals/prompts"))
    args = parser.parse_args()
    print(load_prompt(args.registry, args.version).model_dump_json(indent=2))


if __name__ == "__main__":
    main()
