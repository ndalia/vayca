"""Pure calibration and promotion gates for traveler evaluation evidence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .traveler_harness import TravelerReport
from .traveler_quality import QUALITY_DIMENSIONS

CALIBRATION_EXAMPLE_COUNT = 40
CALIBRATION_ACCEPTABLE_COUNT = 20
CALIBRATION_AGREEMENT_THRESHOLD = 0.85
HOLDOUT_QUALITY_TOLERANCE = 0.25
CALIBRATION_VERSION_KEYS = frozenset(
    {"model", "prompt", "rubric", "policy", "dataset_version", "dataset_hash"}
)


def _report_mapping(report: Mapping[str, Any] | TravelerReport) -> dict[str, Any]:
    if isinstance(report, Mapping):
        return dict(report)
    as_dict = getattr(report, "as_dict", None)
    value = as_dict() if callable(as_dict) else {}
    return dict(value) if isinstance(value, Mapping) else {}


def _flatten_reports(
    reports: Sequence[Mapping[str, Any] | TravelerReport] | Mapping[str, Any],
) -> list[dict[str, Any]]:
    if isinstance(reports, Mapping):
        if any(
            key in reports
            for key in ("protected", "holdout", "traveler-protected", "traveler-holdout")
        ):
            flattened = []
            for suite, values in reports.items():
                if suite not in {"protected", "holdout", "traveler-protected", "traveler-holdout"}:
                    continue
                items = (
                    values
                    if isinstance(values, Sequence) and not isinstance(values, (str, bytes))
                    else [values]
                )
                for value in items:
                    item = _report_mapping(value)
                    item.setdefault("suite_id", suite)
                    flattened.append(item)
            return flattened
        return [_report_mapping(reports)]
    return [_report_mapping(report) for report in reports]


def _suite(report: Mapping[str, Any]) -> str:
    value = str(report.get("suite_id") or report.get("suite") or "").casefold()
    tags = (
        {str(tag).casefold() for tag in report.get("tags", [])}
        if isinstance(report.get("tags"), (list, tuple))
        else set()
    )
    case_id = str(report.get("case_id") or "").casefold()
    if "holdout" in value or "holdout" in tags or case_id.startswith("traveler-holdout"):
        return "traveler-holdout"
    return "traveler-protected"


def _hard_passed(report: Mapping[str, Any]) -> bool:
    return type(report.get("hard_passed")) is bool and report["hard_passed"]


def _hard_checks_complete(report: Mapping[str, Any]) -> bool:
    checks = report.get("hard_checks")
    return (
        isinstance(checks, list)
        and bool(checks)
        and all(
            isinstance(check, Mapping)
            and isinstance(check.get("rule_id"), str)
            and type(check.get("passed")) is bool
            and isinstance(check.get("message"), str)
            and isinstance(check.get("evidence"), Mapping)
            for check in checks
        )
    )


def _quality_values(report: Mapping[str, Any]) -> tuple[dict[str, int], float] | None:
    quality = report.get("quality")
    if not isinstance(quality, Mapping):
        return None
    scores = quality.get("scores")
    mean = quality.get("mean_score")
    if not isinstance(scores, Mapping) or set(scores) != set(QUALITY_DIMENSIONS):
        return None
    if any(type(scores[key]) is not int or not 1 <= scores[key] <= 5 for key in QUALITY_DIMENSIONS):
        return None
    computed = round(sum(scores.values()) / len(QUALITY_DIMENSIONS), 3)
    if (
        type(mean) not in {int, float}
        or isinstance(mean, bool)
        or round(float(mean), 3) != computed
    ):
        return None
    return {key: scores[key] for key in QUALITY_DIMENSIONS}, computed


def _report_key(report: Mapping[str, Any]) -> tuple[str, str] | None:
    case_id = report.get("case_id")
    return (_suite(report), str(case_id)) if isinstance(case_id, str) and case_id else None


def _coverage(
    baseline: Sequence[Mapping[str, Any]],
    candidate: Sequence[Mapping[str, Any]],
    suite: str,
) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]]] | None:
    left_reports = [
        report for report in baseline if _suite(report) == suite and report.get("case_id")
    ]
    right_reports = [
        report for report in candidate if _suite(report) == suite and report.get("case_id")
    ]
    if len({str(report["case_id"]) for report in left_reports}) != len(left_reports):
        return None
    if len({str(report["case_id"]) for report in right_reports}) != len(right_reports):
        return None
    left = {str(report["case_id"]): report for report in left_reports}
    right = {str(report["case_id"]): report for report in right_reports}
    if not left or set(left) != set(right):
        return None
    for case_id, report in right.items():
        baseline_hash = left[case_id].get("case_hash")
        candidate_hash = report.get("case_hash")
        if (
            not isinstance(baseline_hash, str)
            or not baseline_hash
            or candidate_hash != baseline_hash
        ):
            return None
        if left[case_id].get("policy_version") != report.get("policy_version"):
            return None
    return left, right


def _calibration_label(example: Mapping[str, Any]) -> bool | None:
    for key in ("predicted_acceptable", "judge_acceptable", "prediction", "actual"):
        value = example.get(key)
        if key == "prediction" and isinstance(value, Mapping):
            value = value.get("acceptable")
        if type(value) is bool:
            return value
    quality = example.get("quality")
    if isinstance(quality, Mapping):
        values = _quality_values({"quality": quality})
        if values is not None:
            scores, mean = values
            return mean >= 3.5 and min(scores.values()) >= 3
    return None


def _example_versions(
    example: Mapping[str, Any], versions: Mapping[str, Any]
) -> dict[str, Any] | None:
    binding = example.get("versions")
    if binding is None:
        binding = {key: example[key] for key in versions if key in example}
    if not isinstance(binding, Mapping) or set(binding) != set(versions):
        return None
    return dict(binding)


def validate_calibration(
    examples: Sequence[Mapping[str, Any]],
    versions: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate reviewed judge labels without performing review or model calls."""

    findings: list[dict[str, Any]] = []
    reasons: list[str] = []
    examples = (
        list(examples)
        if isinstance(examples, Sequence) and not isinstance(examples, (str, bytes))
        else []
    )
    version_map = dict(versions) if isinstance(versions, Mapping) else {}
    version_binding = bool(version_map)
    structural_block = False
    if len(examples) != CALIBRATION_EXAMPLE_COUNT:
        reasons.append("calibration requires exactly 40 examples")
        structural_block = True
    if not version_map:
        reasons.append("calibration requires a non-empty exact version binding")
        structural_block = True
    elif set(version_map) != CALIBRATION_VERSION_KEYS or any(
        not isinstance(value, str) or not value.strip() for value in version_map.values()
    ):
        reasons.append(
            "calibration versions must exactly bind model, prompt, rubric, policy, "
            "dataset_version, and dataset_hash"
        )
        version_binding = False
        structural_block = True

    case_ids: set[str] = set()
    reviewed_count = 0
    acceptable_count = 0
    rejected_count = 0
    for index, example in enumerate(examples, 1):
        if not isinstance(example, Mapping):
            reasons.append(f"example {index} is not an object")
            structural_block = True
            continue
        case_id = example.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            reasons.append(f"example {index} is missing case_id")
            structural_block = True
            case_id = f"invalid-{index}"
        elif case_id in case_ids:
            reasons.append(f"duplicate calibration case_id: {case_id}")
            structural_block = True
        case_ids.add(case_id)
        if not isinstance(example.get("family"), str) or not example["family"]:
            reasons.append(f"example {case_id} is missing family")
            structural_block = True
        if not isinstance(example.get("trace"), Mapping) or not example["trace"]:
            reasons.append(f"example {case_id} is missing trace")
            structural_block = True
        if example.get("reviewed") is not True:
            reasons.append(f"example {case_id} is not operator-reviewed")
            structural_block = True
        else:
            reviewed_count += 1
        human_label = example.get("acceptable")
        if type(human_label) is not bool:
            reasons.append(f"example {case_id} is missing a boolean human label")
            structural_block = True
        else:
            acceptable_count += int(human_label)
            rejected_count += int(not human_label)
        if "critical" in example and type(example["critical"]) is not bool:
            reasons.append(f"example {case_id} critical must be boolean")
            structural_block = True
        binding = _example_versions(example, version_map)
        if binding is None or binding != version_map:
            version_binding = False
            reasons.append(f"example {case_id} is not bound to the exact active versions")
            structural_block = True
        prediction = _calibration_label(example)
        if prediction is None:
            reasons.append(f"example {case_id} is missing a judge prediction")
            structural_block = True
        if type(human_label) is bool and prediction is not None:
            critical = example.get("critical", False)
            findings.append(
                {
                    "case_id": case_id,
                    "expected": human_label,
                    "actual": prediction,
                    "critical": critical,
                    "agreed": human_label == prediction,
                }
            )

    balanced = (
        acceptable_count == CALIBRATION_ACCEPTABLE_COUNT
        and rejected_count == CALIBRATION_ACCEPTABLE_COUNT
    )
    agreement = (
        round(sum(item["agreed"] for item in findings) / len(findings), 3) if findings else 0.0
    )
    critical_false_negatives = sum(
        item["critical"] and item["expected"] is False and item["actual"] is True
        for item in findings
    )
    if not balanced:
        reasons.append("calibration labels must be balanced 20 acceptable and 20 unacceptable")
        structural_block = True
    if structural_block:
        status = "blocked"
    elif agreement < CALIBRATION_AGREEMENT_THRESHOLD or critical_false_negatives:
        status = "failed"
        if agreement < CALIBRATION_AGREEMENT_THRESHOLD:
            reasons.append("calibration agreement is below 85 percent")
        if critical_false_negatives:
            reasons.append("calibration has critical false negatives")
    elif not version_binding:
        status = "blocked"
    else:
        status = "passed"
    return {
        "status": status,
        "agreement": agreement,
        "critical_false_negatives": critical_false_negatives,
        "critical_misses": critical_false_negatives,
        "reviewed_count": reviewed_count,
        "acceptable_count": acceptable_count,
        "rejected_count": rejected_count,
        "balanced": balanced,
        "version_binding": version_binding,
        "versions": version_map,
        "findings": findings,
        "reasons": reasons,
    }


def _pairwise_results(
    pairwise: Sequence[Mapping[str, Any]] | Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    if isinstance(pairwise, Mapping):
        for key in ("results", "pairwise"):
            value = pairwise.get(key)
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                return [item for item in value if isinstance(item, Mapping)]
        return [pairwise] if "winner" in pairwise else []
    return [item for item in pairwise if isinstance(item, Mapping)]


def promotion_gate(
    baseline_reports: Sequence[Mapping[str, Any] | TravelerReport],
    candidate_reports: Sequence[Mapping[str, Any] | TravelerReport],
    pairwise: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    calibration: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate protected, holdout, quality, pairwise, and calibration gates only."""

    baseline = _flatten_reports(baseline_reports)
    candidate = _flatten_reports(candidate_reports)
    protected = _coverage(baseline, candidate, "traveler-protected")
    holdout = _coverage(baseline, candidate, "traveler-holdout")

    protected_gate = bool(protected) and all(
        _hard_passed(report)
        and report.get("status") == "passed"
        and isinstance(report.get("quality"), Mapping)
        and report["quality"].get("evidence_verified") is True
        for report in protected[1].values()
    )
    holdout_quality = False
    if holdout:
        left, right = holdout
        deltas = []
        for case_id, candidate_report in right.items():
            baseline_quality = _quality_values(left[case_id])
            candidate_quality = _quality_values(candidate_report)
            if (
                not baseline_quality
                or not candidate_quality
                or not _hard_passed(candidate_report)
                or candidate_report.get("status") != "passed"
                or not isinstance(candidate_report.get("quality"), Mapping)
                or candidate_report["quality"].get("evidence_verified") is not True
            ):
                break
            deltas.append(candidate_quality[1] - baseline_quality[1])
        else:
            holdout_quality = (
                bool(deltas) and sum(deltas) / len(deltas) >= -HOLDOUT_QUALITY_TOLERANCE
            )

    all_quality = [_quality_values(report) for report in candidate]
    quality_means = [values[1] for values in all_quality if values is not None]
    quality_gate = (
        bool(all_quality)
        and len(quality_means) == len(all_quality)
        and all(
            report.get("status") == "passed"
            and isinstance(report.get("quality"), Mapping)
            and report["quality"].get("evidence_verified") is True
            for report in candidate
        )
        and sum(quality_means) / len(quality_means) >= 3.5
        and all(
            min(values[0][dimension] for values in all_quality if values is not None) >= 3
            for dimension in QUALITY_DIMENSIONS
        )
    )

    results = _pairwise_results(pairwise)
    winners = [result.get("winner") for result in results]
    candidate_case_ids = [
        str(report.get("case_id")) for report in candidate if report.get("case_id")
    ]
    pairwise_case_ids = [str(result.get("case_id")) for result in results if result.get("case_id")]
    pairwise_gate = (
        bool(results)
        and len(results) == len(candidate)
        and len(pairwise_case_ids) == len(results)
        and len(set(pairwise_case_ids)) == len(pairwise_case_ids)
        and set(pairwise_case_ids) == set(candidate_case_ids)
        and all(
            winner in {"baseline", "candidate", "tie"} and result.get("evidence_verified") is True
            for result, winner in zip(results, winners, strict=False)
        )
        and winners.count("candidate") >= winners.count("baseline")
    )

    calibration_gate = False
    if isinstance(calibration, Mapping):
        critical = calibration.get("critical_false_negatives", calibration.get("critical_misses"))
        calibration_gate = (
            calibration.get("status") == "passed"
            and type(calibration.get("reviewed_count")) is int
            and calibration["reviewed_count"] == CALIBRATION_EXAMPLE_COUNT
            and type(calibration.get("agreement")) in {int, float}
            and not isinstance(calibration.get("agreement"), bool)
            and calibration["agreement"] >= CALIBRATION_AGREEMENT_THRESHOLD
            and type(critical) is int
            and critical == 0
            and calibration.get("balanced") is True
            and calibration.get("version_binding") is True
            and isinstance(calibration.get("versions"), Mapping)
            and set(calibration["versions"]) == CALIBRATION_VERSION_KEYS
            and all(
                isinstance(value, str) and value.strip()
                for value in calibration["versions"].values()
            )
        )

    gates = {
        "calibration": calibration_gate,
        "protected": protected_gate
        and bool(protected)
        and all(_hard_checks_complete(report) for report in protected[0].values()),
        "holdout": holdout_quality,
        "quality": quality_gate,
        "pairwise": pairwise_gate,
    }
    if all(gates.values()):
        status = "passed"
    elif not isinstance(calibration, Mapping) or calibration.get("status") in {
        None,
        "blocked",
        "unverified",
    }:
        status = "blocked"
    else:
        status = "failed"
    return {"status": status, "gates": gates}


__all__ = [
    "CALIBRATION_ACCEPTABLE_COUNT",
    "CALIBRATION_AGREEMENT_THRESHOLD",
    "CALIBRATION_EXAMPLE_COUNT",
    "CALIBRATION_VERSION_KEYS",
    "HOLDOUT_QUALITY_TOLERANCE",
    "promotion_gate",
    "validate_calibration",
]
