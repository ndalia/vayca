from scg.experiments.audit import audit_results, compare_architecture_runs
from scg.schema import BenchmarkQuestion, ExperimentResult


def _question(question_id: str, question_type: str, answer: str, choices: list[str]):
    return BenchmarkQuestion(
        question_id=question_id,
        world_id="world-1",
        question_type=question_type,
        query_time=None,
        question="Which answer?",
        candidate_answers=choices,
        answer=answer,
        target_domain="books",
        metadata={"answer_position": choices.index(answer)},
    )


def _result(question_id: str, architecture: str, answer: str, question_type: str):
    return ExperimentResult(
        experiment_id="audit",
        question_id=question_id,
        architecture=architecture,
        answer=answer,
        score=float(answer == {"q1": "A", "q2": "B", "q3": "INSUFFICIENT_EVIDENCE"}[question_id]),
        metadata={"question_type": question_type, "evidence_recall": 1.0},
    )


def test_audit_reports_positions_and_reproducible_paired_stats():
    questions = [
        _question("q1", "domain_affinity", "A", ["A", "B", "INSUFFICIENT_EVIDENCE"]),
        _question("q2", "cross_domain", "B", ["A", "B", "INSUFFICIENT_EVIDENCE"]),
        _question(
            "q3", "abstention", "INSUFFICIENT_EVIDENCE", ["A", "B", "INSUFFICIENT_EVIDENCE"]
        ),
    ]
    baseline = [
        _result("q1", "person_summary", "B", "domain_affinity"),
        _result("q2", "person_summary", "B", "cross_domain"),
        _result("q3", "person_summary", "A", "abstention"),
    ]
    scg = [
        _result(
            question.question_id,
            "social_context_graph",
            question.answer,
            question.question_type,
        )
        for question in questions
    ]
    first = audit_results(baseline + scg, questions, seed=7, bootstrap_samples=200)
    second = audit_results(baseline + scg, questions, seed=7, bootstrap_samples=200)
    assert first == second
    assert first["gold_answer_position_distribution"] == {"0": 1, "1": 1, "2": 1}
    assert first["architectures"]["social_context_graph"]["accuracy"] == 1.0
    assert first["paired_scg_minus_baseline"]["person_summary"]["n"] == 3

    control = [
        _result("q1", "social_context_graph", "B", "domain_affinity"),
        _result("q2", "social_context_graph", "B", "cross_domain"),
        _result("q3", "social_context_graph", "A", "abstention"),
    ]
    comparison = compare_architecture_runs(scg, control)
    assert comparison["same_question_set"] is True
    assert comparison["original_accuracy"] == 1.0
    assert comparison["control_accuracy"] == 1 / 3
