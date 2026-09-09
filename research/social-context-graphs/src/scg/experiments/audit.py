"""Small-sample bias and sensitivity checks for Phase II model runs."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any

import numpy as np

from scg.benchmark.generate import INSUFFICIENT_EVIDENCE
from scg.schema import BenchmarkQuestion, ExperimentResult


def _score(result: ExperimentResult, question: BenchmarkQuestion) -> float:
    return (
        float(result.score)
        if result.score is not None
        else float(result.answer == question.answer)
    )


def _position(answer: str | None, choices: list[str]) -> str:
    if answer is None or answer not in choices:
        return "unparsed"
    return str(choices.index(answer))


def _mean(values: list[float]) -> float | None:
    return float(np.mean(values)) if values else None


def _paired_statistics(
    deltas: np.ndarray, seed: int, samples: int
) -> dict[str, Any]:
    if len(deltas) == 0:
        return {"n": 0, "mean_delta": None, "bootstrap_95ci": None, "sign_flip_p": None}
    if samples < 1:
        raise ValueError("samples must be positive")
    rng = np.random.default_rng(seed)
    bootstrap = rng.choice(deltas, size=(samples, len(deltas)), replace=True).mean(axis=1)
    null = (
        rng.choice(np.array([-1.0, 1.0]), size=(samples, len(deltas))) * deltas
    ).mean(axis=1)
    observed = float(np.mean(deltas))
    p_value = (np.count_nonzero(np.abs(null) >= abs(observed)) + 1) / (samples + 1)
    return {
        "n": int(len(deltas)),
        "mean_delta": observed,
        "bootstrap_95ci": [
            float(np.percentile(bootstrap, 2.5)),
            float(np.percentile(bootstrap, 97.5)),
        ],
        "sign_flip_p": float(p_value),
    }


def _indexed_results(results: list[ExperimentResult]) -> dict[tuple[str, str], ExperimentResult]:
    indexed: dict[tuple[str, str], ExperimentResult] = {}
    for result in results:
        key = (result.architecture, result.question_id)
        if key in indexed:
            raise ValueError(f"duplicate result: {key[0]} / {key[1]}")
        indexed[key] = result
    return indexed


def audit_results(
    results: list[ExperimentResult],
    questions: list[BenchmarkQuestion],
    seed: int = 42,
    bootstrap_samples: int = 10_000,
) -> dict[str, Any]:
    """Summarize imbalance, retrieval, and paired uncertainty checks."""

    question_by_id = {question.question_id: question for question in questions}
    if len(question_by_id) != len(questions):
        raise ValueError("duplicate benchmark question")
    for question in questions:
        answer_position = question.candidate_answers.index(question.answer)
        stored_position = question.metadata.get("answer_position")
        if stored_position is not None and int(stored_position) != answer_position:
            raise ValueError(f"answer position mismatch: {question.question_id}")

    _indexed_results(results)
    by_architecture: dict[str, list[ExperimentResult]] = defaultdict(list)
    for result in results:
        if result.question_id not in question_by_id:
            raise ValueError(f"result references unknown question: {result.question_id}")
        by_architecture[result.architecture].append(result)

    architecture_stats: dict[str, Any] = {}
    for architecture, architecture_results in sorted(by_architecture.items()):
        by_type: dict[str, list[float]] = defaultdict(list)
        by_gold_position: dict[str, list[float]] = defaultdict(list)
        predicted_positions: Counter[str] = Counter()
        evidence_recalls: list[float] = []
        retrieved_documents: list[float] = []
        unparsed = 0
        result_question_ids = set()
        for result in architecture_results:
            question = question_by_id[result.question_id]
            score = _score(result, question)
            gold_position = str(question.candidate_answers.index(question.answer))
            predicted_position = _position(result.answer, question.candidate_answers)
            by_type[question.question_type].append(score)
            by_gold_position[gold_position].append(score)
            predicted_positions[predicted_position] += 1
            result_question_ids.add(result.question_id)
            if predicted_position == "unparsed":
                unparsed += 1
            if result.metadata.get("evidence_recall") is not None:
                evidence_recalls.append(float(result.metadata["evidence_recall"]))
            if result.metadata.get("retrieved_document_count") is not None:
                retrieved_documents.append(float(result.metadata["retrieved_document_count"]))
        architecture_stats[architecture] = {
            "question_count": len(architecture_results),
            "missing_question_count": len(set(question_by_id) - result_question_ids),
            "accuracy": _mean(
                [
                    _score(result, question_by_id[result.question_id])
                    for result in architecture_results
                ]
            ),
            "accuracy_by_question_type": {
                key: _mean(values) for key, values in sorted(by_type.items())
            },
            "accuracy_by_gold_answer_position": {
                key: _mean(values) for key, values in sorted(by_gold_position.items())
            },
            "predicted_answer_position_distribution": dict(sorted(predicted_positions.items())),
            "unparsed_count": unparsed,
            "mean_evidence_recall": _mean(evidence_recalls),
            "mean_retrieved_documents": _mean(retrieved_documents),
        }

    paired: dict[str, Any] = {}
    scg = {
        result.question_id: _score(result, question_by_id[result.question_id])
        for result in by_architecture.get("social_context_graph", [])
    }
    for architecture in sorted(by_architecture):
        if architecture == "social_context_graph":
            continue
        baseline = {
            result.question_id: _score(result, question_by_id[result.question_id])
            for result in by_architecture[architecture]
        }
        common_ids = sorted(set(scg).intersection(baseline))
        deltas = np.array([scg[qid] - baseline[qid] for qid in common_ids], dtype=float)
        paired[architecture] = _paired_statistics(deltas, seed, bootstrap_samples)

    gold_positions = Counter(
        str(question.candidate_answers.index(question.answer)) for question in questions
    )
    return {
        "question_count": len(questions),
        "question_type_distribution": dict(
            sorted(Counter(question.question_type for question in questions).items())
        ),
        "gold_answer_position_distribution": dict(sorted(gold_positions.items())),
        "architectures": architecture_stats,
        "paired_scg_minus_baseline": paired,
        "seed": seed,
        "bootstrap_samples": bootstrap_samples,
        "known_limitations": [
            "The benchmark labels are derived from the same affinity computation as the SCG edges.",
            "Architectures do not currently have equal evidence recall or prompt/document budgets.",
            "This is one model, one deterministic decode, and a small held-out test set.",
        ],
    }


def compare_architecture_runs(
    original_results: list[ExperimentResult],
    control_results: list[ExperimentResult],
    architecture: str = "social_context_graph",
) -> dict[str, Any]:
    """Compare a run with a paired label-blind control."""

    original = {
        result.question_id: result
        for result in original_results
        if result.architecture == architecture
    }
    control = {
        result.question_id: result
        for result in control_results
        if result.architecture == architecture
    }
    common_ids = sorted(set(original).intersection(control))
    by_type: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    answer_changes = 0
    original_correct_control_wrong = 0
    original_wrong_control_correct = 0
    for question_id in common_ids:
        before = original[question_id]
        after = control[question_id]
        before_score = float(before.score or 0.0)
        after_score = float(after.score or 0.0)
        question_type = str(before.metadata.get("question_type", "unknown"))
        by_type[question_type]["original"].append(before_score)
        by_type[question_type]["control"].append(after_score)
        if before.answer != after.answer:
            answer_changes += 1
        if before_score > after_score:
            original_correct_control_wrong += 1
        elif after_score > before_score:
            original_wrong_control_correct += 1

    original_accuracy = _mean([float(original[qid].score or 0.0) for qid in common_ids])
    control_accuracy = _mean([float(control[qid].score or 0.0) for qid in common_ids])
    return {
        "architecture": architecture,
        "same_question_set": set(original) == set(control),
        "original_only_count": len(set(original) - set(control)),
        "control_only_count": len(set(control) - set(original)),
        "paired_question_count": len(common_ids),
        "original_accuracy": original_accuracy,
        "control_accuracy": control_accuracy,
        "control_minus_original_accuracy": (
            control_accuracy - original_accuracy
            if original_accuracy is not None and control_accuracy is not None
            else None
        ),
        "answer_changed_count": answer_changes,
        "original_correct_control_wrong": original_correct_control_wrong,
        "original_wrong_control_correct": original_wrong_control_correct,
        "accuracy_by_question_type": {
            question_type: {
                "original": _mean(values["original"]),
                "control": _mean(values["control"]),
            }
            for question_type, values in sorted(by_type.items())
        },
        "control_abstention_count": sum(
            result.answer == INSUFFICIENT_EVIDENCE for result in control.values()
        ),
    }


def audit_markdown(
    audit: dict[str, Any], original_run_id: str, control: dict[str, Any] | None = None
) -> str:
    lines = [
        "# Phase II bias and sensitivity audit",
        "",
        f"- Original run: `{original_run_id}`",
        f"- Questions: {audit['question_count']}",
        f"- Bootstrap samples: `{audit['bootstrap_samples']}`",
        "",
        "## Balance and retrieval checks",
        "",
        f"- Question types: `"
        f"{json.dumps(audit['question_type_distribution'], sort_keys=True)}`",
        f"- Gold answer positions: `"
        f"{json.dumps(audit['gold_answer_position_distribution'], sort_keys=True)}`",
        "",
        "| Architecture | n | Accuracy | Accuracy by gold position | Predicted positions "
        "| Evidence recall |",
        "|---|---:|---:|---|---|---:|",
    ]
    for architecture, values in audit["architectures"].items():
        evidence = values["mean_evidence_recall"]
        gold_positions = json.dumps(values["accuracy_by_gold_answer_position"], sort_keys=True)
        predicted_positions = json.dumps(
            values["predicted_answer_position_distribution"], sort_keys=True
        )
        evidence_text = f"{evidence:.1%}" if evidence is not None else "n/a"
        lines.append(
            f"| {architecture} | {values['question_count']} | {values['accuracy']:.1%} | "
            f"`{gold_positions}` | `{predicted_positions}` | {evidence_text} |"
        )
    lines.extend(["", "## Paired SCG advantage", ""])
    lines.extend(
        [
            "Positive mean delta means SCG was more accurate on the same questions. "
            "The p-value is a paired sign-flip diagnostic, not proof of generalization.",
            "",
            "| Baseline | n | Mean accuracy delta | Bootstrap 95% CI | Sign-flip p |",
            "|---|---:|---:|---|---:|",
        ]
    )
    for architecture, values in audit["paired_scg_minus_baseline"].items():
        ci = values["bootstrap_95ci"]
        lines.append(
            f"| {architecture} | {values['n']} | {values['mean_delta']:.1%} | "
            f"[{ci[0]:.1%}, {ci[1]:.1%}] | {values['sign_flip_p']:.4f} |"
        )
    if control is not None:
        lines.extend(
            [
                "",
                "## Label-blind SCG control",
                "",
                "The control used the same questions, world split, candidate order, model, and "
                "deterministic decoding, but removed affinity weight, support, and confidence "
                "from derived-edge text.",
                "",
                f"- Control run: `{control.get('control_run_id', 'unknown')}`",
                f"- Same question set: `{control['same_question_set']}`",
                f"- Original accuracy: `{control['original_accuracy']:.1%}`",
                f"- Label-blind accuracy: `{control['control_accuracy']:.1%}`",
                f"- Accuracy change: `{control['control_minus_original_accuracy']:.1%}`",
                f"- Answer changes: `{control['answer_changed_count']}` / "
                f"`{control['paired_question_count']}`",
                "- Original-correct to control-wrong: "
                f"`{control['original_correct_control_wrong']}`",
                "- Original-wrong to control-correct: "
                f"`{control['original_wrong_control_correct']}`",
                "",
            ]
        )
    lines.extend(
        [
            "## Interpretation limits",
            "",
            *[f"- {limitation}" for limitation in audit["known_limitations"]],
            "- A label-blind result that collapses indicates the original prompt carried label "
            "information; a result that survives is stronger evidence, but still not an "
            "unbiased causal estimate.",
            "",
        ]
    )
    return "\n".join(lines)
