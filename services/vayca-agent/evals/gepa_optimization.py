"""Offline GEPA intent-prompt experiment; never imported by the agent request path."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, TypedDict, cast

from gepa import optimize
from gepa.core.adapter import EvaluationBatch, GEPAAdapter
from gepa.core.callbacks import IterationStartEvent
from openai.types.chat import ChatCompletionMessageParam

from vayca_agent.services.evaluation_budget import model_cost
from vayca_agent.services.itinerary_replanning import ReplanIntent

from .prompt_registry import PromptRecord, load_prompt, save_prompt


class Budget(TypedDict):
    examples: int
    metric_calls: int
    llm_calls: int
    usd: str


BUDGETS: dict[str, Budget] = {
    "smoke": {"examples": 2, "metric_calls": 8, "llm_calls": 14, "usd": "0.10"},
    "small": {"examples": 8, "metric_calls": 40, "llm_calls": 55, "usd": "0.50"},
    "standard": {"examples": 24, "metric_calls": 160, "llm_calls": 200, "usd": "2.00"},
}


@dataclass
class Usage:
    llm_calls: int = 0
    reflection_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost: str = "0"
    reserved_cost: str = "0"


class IterationCounter:
    def __init__(self) -> None:
        self.count = 0

    def on_iteration_start(self, event: IterationStartEvent) -> None:
        self.count += 1


class BoundedModel:
    """One local accounting path covers task and reflection calls, with no retries."""

    def __init__(self, model: str, budget: Mapping[str, Any], usage: Usage) -> None:
        from openai import OpenAI

        self.client = OpenAI(max_retries=0, timeout=30)
        self.model, self.budget, self.usage = model, budget, usage

    def __call__(self, messages: list[dict] | str) -> str:
        if isinstance(messages, str):
            self.usage.reflection_calls += 1
            messages = [{"role": "user", "content": messages}]
        maximum_output = 1200
        input_bytes = len(json.dumps(messages).encode()) + 1024
        reserve = model_cost(self.model, input_bytes, maximum_output)
        if reserve is None:
            raise ValueError("Model pricing unknown; refusing an unbudgeted paid run")
        cost = Decimal(self.usage.reserved_cost) + reserve
        if self.usage.llm_calls >= self.budget["llm_calls"] or cost > Decimal(self.budget["usd"]):
            raise ValueError("Optimization call/cost budget exhausted")
        self.usage.llm_calls += 1
        self.usage.reserved_cost = str(cost)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=cast(list[ChatCompletionMessageParam], messages),
            max_completion_tokens=maximum_output,
        )
        if response.usage is None:
            raise ValueError(
                "Provider omitted usage; stopping with conservative reservation retained"
            )
        tokens = response.usage
        self.usage.input_tokens += tokens.prompt_tokens
        self.usage.output_tokens += tokens.completion_tokens
        actual = model_cost(self.model, tokens.prompt_tokens, tokens.completion_tokens)
        assert actual is not None
        self.usage.estimated_cost = str(Decimal(self.usage.estimated_cost) + actual)
        # Release unused reservation only after observed usage is available.
        self.usage.reserved_cost = str(cost - reserve + actual)
        if Decimal(self.usage.reserved_cost) > Decimal(self.budget["usd"]):
            raise ValueError("Provider usage exceeded the reserved optimization cost budget")
        return response.choices[0].message.content or ""


class ReplanAdapter(GEPAAdapter):
    def __init__(
        self, model: Callable, evaluate_case: Callable, max_evaluations: int | None = None
    ) -> None:
        self.model, self.evaluate_case = model, evaluate_case
        self.evaluations = 0
        self.max_evaluations = max_evaluations

    def evaluate(
        self, batch: list[dict], candidate: dict[str, str], capture_traces: bool = False
    ) -> EvaluationBatch:
        if set(candidate) != {"replan_instructions"}:
            raise ValueError("Only replanning instructions are optimizable")
        if (
            self.max_evaluations is not None
            and self.evaluations + len(batch) > self.max_evaluations
        ):
            raise ValueError("Optimization metric budget exhausted")
        outputs, trajectories = [], []
        for case in batch:
            if case.get("split") not in {"train", "validation"}:
                raise ValueError("Final test or unlabeled cases cannot enter optimization")
            self.evaluations += 1
            inputs = {key: case[key] for key in ("message", "view", "day", "now") if key in case}
            text = self.model(
                [
                    {"role": "system", "content": candidate["replan_instructions"]},
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "input": inputs,
                                "schema": ReplanIntent.model_json_schema(),
                                "response_format": "Return one JSON object only, without markdown.",
                            }
                        ),
                    },
                ]
            )
            try:
                intent = ReplanIntent.model_validate_json(text)
                intent = intent.model_copy(update={"raw": str(case["message"])})
            except (ValueError, TypeError) as error:
                result = {
                    "score": 0.0,
                    "hard_constraint_pass": False,
                    "textual_feedback": f"Invalid structured intent: {type(error).__name__}",
                }
            else:
                result = self.evaluate_case(case, intent_override=intent)
            outputs.append(result)
            trajectories.append({"input": inputs, "output": text, "evaluation": result})
        return EvaluationBatch(
            outputs=outputs,
            scores=[cast(float, row["score"]) for row in outputs],
            trajectories=trajectories if capture_traces else None,
        )

    def make_reflective_dataset(
        self,
        candidate: dict[str, str],
        eval_batch: EvaluationBatch,
        components_to_update: list[str],
    ) -> dict:
        if components_to_update != ["replan_instructions"]:
            raise ValueError("Only replanning instructions are optimizable")
        return {
            "replan_instructions": [
                {
                    "Inputs": row["input"],
                    "Generated Outputs": row["output"],
                    "Feedback": {
                        "score": row["evaluation"]["score"],
                        "diagnostic": row["evaluation"]["textual_feedback"],
                        "execution_trace": row["evaluation"].get("trace", {}),
                        "deterministic_metrics": row["evaluation"].get("deterministic_metrics", {}),
                    },
                }
                for row in eval_batch.trajectories or []
            ]
        }


def run_optimization(
    cases: list[dict],
    evaluate_case: Callable,
    *,
    budget: str,
    registry: Path,
    output: Path,
    version: str = "replan-v1",
) -> dict[str, Any]:
    if not os.getenv("OPENAI_API_KEY"):
        raise ValueError("BLOCKED: OPENAI_API_KEY is not configured; no paid calls made")
    limits = BUDGETS[budget]
    train = [case for case in cases if case["split"] == "train"][: limits["examples"]]
    validation = [case for case in cases if case["split"] == "validation"][: limits["examples"]]
    if not train or not validation:
        raise ValueError("Disjoint train and validation cases are required")
    if {case["id"] for case in train} & {case["id"] for case in validation}:
        raise ValueError("Train/validation IDs overlap")
    baseline = load_prompt(registry, version)
    usage = Usage()
    model = BoundedModel(baseline.model, limits, usage)
    run_id = datetime.now(UTC).strftime("gepa-%Y%m%dT%H%M%S%f")
    output.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "run_id": run_id,
        "budget": budget,
        "status": "failed",
        "scope": "offline_intent_experiment",
        "production_activated": False,
        "examples": len(train) + len(validation),
        "test_examples": 0,
    }
    counter = IterationCounter()
    adapter = ReplanAdapter(model, evaluate_case, limits["metric_calls"])
    try:
        result: Any = optimize(
            seed_candidate={"replan_instructions": baseline.text},
            trainset=train,
            valset=validation,
            adapter=adapter,
            reflection_lm=cast(Any, model),
            max_metric_calls=max(1, limits["metric_calls"] - len(validation)),
            reflection_minibatch_size=1,
            reflection_prompt_template=(
                "Improve only the replanning instructions below. Do not memorize example IDs or "
                "names. Preserve security, privacy, hard constraints, and the output schema. "
                "Use concise failure diagnostics; do not request hidden reasoning.\n"
                "Current instructions: <curr_param>\nEvaluation feedback: <side_info>\n"
                "Return new instructions inside triple backticks."
            ),
            callbacks=[cast(Any, counter)],
            skip_perfect_score=False,
            use_merge=False,
            seed=0,
        )
        best = result.best_idx
        text = result.candidates[best]["replan_instructions"]
        # Re-evaluate validation, never the final test, after optimization selection.
        replay = adapter.evaluate(validation, {"replan_instructions": text}, True)
        record = PromptRecord(
            prompt_id=baseline.prompt_id,
            prompt_type="replan",
            version=run_id,
            parent_version=baseline.version,
            text=text,
            optimization_run=run_id,
            validation_score=sum(replay.scores) / len(replay.scores),
            model=baseline.model,
            metadata={
                "scope": report["scope"],
                "production_activated": False,
                "baseline_validation_score": result.val_aggregate_scores[0],
            },
        )
        save_prompt(registry, record)
        report.update(
            status="candidate",
            candidate_version=record.version,
            baseline_score=result.val_aggregate_scores[0],
            candidate_score=record.validation_score,
            candidates=len(result.candidates),
            full_validation_evaluations=result.num_full_val_evals,
            metric_calls=adapter.evaluations,
            optimization_metric_calls=result.total_metric_calls,
            replay=replay.outputs,
        )
    finally:
        report["usage"] = asdict(usage)
        report["reflection_calls"] = usage.reflection_calls
        report["gepa_iterations"] = counter.count
        report["metric_calls"] = adapter.evaluations
        (output / f"{run_id}.json").write_text(json.dumps(report, indent=2) + "\n")
        model.client.close()
    return report


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=["replan"])
    parser.add_argument("--budget", choices=BUDGETS, default="smoke")
    parser.add_argument("--registry", type=Path, default=Path("evals/prompts"))
    parser.add_argument("--output", type=Path, default=Path("evals/results"))
    args = parser.parse_args()
    from .replan_evaluation import cases, run_case

    try:
        print(
            json.dumps(
                run_optimization(
                    cases(),
                    run_case,
                    budget=args.budget,
                    registry=args.registry,
                    output=args.output,
                ),
                indent=2,
            )
        )
    except ValueError as error:
        parser.exit(2, str(error) + "\n")
    except Exception as error:
        parser.exit(2, f"Optimization failed ({type(error).__name__}); inspect the usage report.\n")


if __name__ == "__main__":
    main()
