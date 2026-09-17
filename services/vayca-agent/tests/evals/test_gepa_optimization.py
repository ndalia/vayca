"""Credential-free official SDK plumbing checks, not model-quality claims."""

import hashlib
import json
from types import SimpleNamespace

import pytest
from evals.gepa_optimization import ReplanAdapter, run_optimization
from evals.prompt_registry import PromptRecord, load_prompt, promotion_report, save_prompt
from gepa import optimize


def test_registry_is_immutable_and_promotion_requires_complete_validation(tmp_path):
    prompt = PromptRecord(
        prompt_id="replan",
        prompt_type="replan",
        version="v1",
        text="Preserve commitments",
        model="fixture",
        status="production",
    )
    save_prompt(tmp_path, prompt)
    with pytest.raises(FileExistsError):
        save_prompt(tmp_path, prompt.model_copy(update={"text": "overwrite"}))
    assert load_prompt(tmp_path, "v1").text == prompt.text
    with pytest.raises(ValueError):
        load_prompt(tmp_path, "../v1")
    assert not promotion_report({"score": 0.1}, {"score": 0.9})["eligible_for_review"]
    evidence = {
        "split": "validation",
        "dataset_hash": "fixture",
        "score": 0.5,
        "hard_constraint_pass_rate": 1,
        "change_satisfaction": 1,
        "preservation_rate": 1,
        "invalidated_decision_recall": 1,
        "preference_fit": 0.8,
        "groundedness": 1,
        "collateral_change_rate": 0,
        "latency_ms": 100,
        "estimated_cost": 0.01,
    }
    baseline = prompt
    candidate = prompt.model_copy(
        update={
            "version": "v2",
            "parent_version": "v1",
            "optimization_run": "run1",
            "status": "candidate",
        }
    )
    a = {
        **evidence,
        "prompt_version": "v1",
        "model": "fixture",
        "prompt_sha256": hashlib.sha256(prompt.text.encode()).hexdigest(),
    }
    b = {**a, "prompt_version": "v2", "score": 0.6, "optimization_run": "run1"}
    assert promotion_report(a, b, baseline_prompt=baseline, candidate_prompt=candidate)[
        "eligible_for_review"
    ]
    for invalid_update in (
        {"status": "retired"},
        {"prompt_type": "trip-generation"},
        {"version": "v1", "parent_version": "v1"},
    ):
        invalid = promotion_report(
            a,
            b,
            baseline_prompt=baseline,
            candidate_prompt=candidate.model_copy(update=invalid_update),
        )
        assert not invalid["eligible_for_review"]
    invalid_metric = promotion_report(
        a,
        {**b, "preference_fit": 2.0},
        baseline_prompt=baseline,
        candidate_prompt=candidate,
    )
    assert not invalid_metric["eligible_for_review"]
    (tmp_path / "wrong.json").write_text(prompt.model_dump_json())
    with pytest.raises(ValueError, match="filename"):
        load_prompt(tmp_path, "wrong")
    (tmp_path / "mismatched.json").write_text(
        prompt.model_copy(update={"version": "v2"}).model_dump_json()
    )
    with pytest.raises(ValueError, match="filename"):
        load_prompt(tmp_path, "mismatched")
    bad = promotion_report(evidence, {**evidence, "score": 0.9, "collateral_change_rate": 0.2})
    assert not bad["eligible_for_review"]


def test_official_gepa_executes_adapter_and_feedback_without_test_leakage():
    seen = []

    def synthetic_model(messages):
        seen.append(messages)
        if isinstance(messages, str):
            return "```\nPreserve all commitments and recognize fatigue.\n```"
        assert "secret_expected" not in json.dumps(messages)
        return '{"raw":"I am tired", "tired":true}'

    def synthetic_evaluator(case, *, intent_override):
        return {
            "score": 0.5,
            "hard_constraint_pass": True,
            "textual_feedback": "Fixture feedback; confirm affected dependencies.",
        }

    adapter = ReplanAdapter(synthetic_model, synthetic_evaluator)
    train = {"id": "train", "split": "train", "message": "I am tired", "secret_expected": ["gold"]}
    validation = {**train, "id": "validation", "split": "validation"}
    result = optimize(
        seed_candidate={"replan_instructions": "Initial instructions"},
        trainset=[train],
        valset=[validation],
        adapter=adapter,
        reflection_lm=synthetic_model,
        max_metric_calls=5,
        reflection_minibatch_size=1,
        skip_perfect_score=False,
        seed=0,
    )
    assert result.total_metric_calls >= 3
    assert any(isinstance(value, str) and "Fixture feedback" in value for value in seen)
    with pytest.raises(ValueError, match="Final test"):
        adapter.evaluate([{**train, "split": "test"}], {"replan_instructions": "x"})
    with pytest.raises(ValueError, match="unlabeled"):
        adapter.evaluate([{**train, "split": None}], {"replan_instructions": "x"})
    with pytest.raises(ValueError, match="Only replanning"):
        adapter.evaluate([train], {"security": "change"})


def test_missing_credentials_stops_before_any_model_call(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="BLOCKED"):
        run_optimization([], lambda case: {}, budget="smoke", registry=tmp_path, output=tmp_path)


def test_paid_call_budget_reserves_before_invocation(monkeypatch):
    import openai
    from evals.gepa_optimization import BoundedModel, Usage

    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10),
            choices=[SimpleNamespace(message=SimpleNamespace(content="result"))],
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: client)
    usage = Usage()
    model = BoundedModel("gpt-4.1-mini", {"llm_calls": 1, "usd": "0.10"}, usage)
    assert model("reflection") == "result"
    with pytest.raises(ValueError, match="budget exhausted"):
        model([{"role": "user", "content": "next"}])
    assert len(calls) == 1
    assert usage.llm_calls == 1 and usage.input_tokens == 100 and usage.output_tokens == 10
    assert float(usage.estimated_cost) > 0


def test_paid_call_rejects_provider_usage_above_cost_budget(monkeypatch):
    import openai
    from evals.gepa_optimization import BoundedModel, Usage

    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=100_000),
            choices=[SimpleNamespace(message=SimpleNamespace(content="result"))],
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(openai, "OpenAI", lambda **kwargs: client)
    usage = Usage()
    model = BoundedModel("gpt-4.1-mini", {"llm_calls": 1, "usd": "0.10"}, usage)
    with pytest.raises(ValueError, match="exceeded"):
        model("reflection")
    assert len(calls) == 1
    assert float(usage.estimated_cost) > 0.10


def test_candidate_prompt_changes_validated_intent_and_feedback_has_trace():
    def model(messages):
        return json.dumps({"raw": "tired", "tired": "fatigue" in messages[0]["content"]})

    def evaluate(case, *, intent_override):
        return {
            "score": float(intent_override.tired),
            "textual_feedback": "fatigue diagnostic",
            "trace": {"affected_ids": ["walk"]},
            "deterministic_metrics": {"recall": 1},
        }

    adapter = ReplanAdapter(model, evaluate, max_evaluations=2)
    case = {"message": "I am tired", "split": "train"}
    assert adapter.evaluate([case], {"replan_instructions": "baseline"}).scores == [0]
    result = adapter.evaluate([case], {"replan_instructions": "fatigue"}, True)
    assert result.scores == [1]
    feedback = adapter.make_reflective_dataset({}, result, ["replan_instructions"])
    assert feedback["replan_instructions"][0]["Feedback"]["execution_trace"]["affected_ids"] == [
        "walk"
    ]
    with pytest.raises(ValueError, match="metric budget"):
        adapter.evaluate([case], {"replan_instructions": "fatigue"})


def test_evaluator_bugs_are_not_mislabeled_as_bad_model_output():
    def broken_evaluator(*args, **kwargs):
        raise ValueError("broken evaluator")

    adapter = ReplanAdapter(lambda _: '{"raw":"tired","tired":true}', broken_evaluator)
    with pytest.raises(ValueError, match="broken evaluator"):
        adapter.evaluate(
            [{"id": "one", "split": "train", "message": "tired"}],
            {"replan_instructions": "interpret the change"},
        )
