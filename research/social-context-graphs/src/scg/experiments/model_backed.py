"""Phase II evaluation through a model-backed completion client."""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from time import perf_counter
from typing import Any, Protocol

from scg.experiments.phase2 import (
    ARCHITECTURES,
    _evidence_recall,
    _render_prompt,
    _Retriever,
    build_memory,
)
from scg.schema import BenchmarkQuestion, EgoWorld, ExperimentResult


@dataclass(frozen=True)
class ModelResponse:
    text: str
    model: str | None = None
    usage: dict[str, Any] | None = None


class CompletionClient(Protocol):
    model: str

    def complete(self, prompt: str) -> ModelResponse:
        ...


class OpenAIResponsesClient:
    """Small stdlib client matching the existing VAYCA Responses API call."""

    reasoner = "openai_responses_v1"

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4.1-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout: float = 90.0,
        max_retries: int = 2,
        system_prompt: str | None = None,
        max_output_tokens: int = 32,
    ) -> None:
        if not api_key.strip():
            raise ValueError("api_key must not be empty")
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.system_prompt = system_prompt or (
            "Answer the user's question using only the supplied memory. "
            "Return a JSON object with one string field named answer. "
            "The value must be exactly one supplied choice."
        )
        self.max_output_tokens = max_output_tokens

    def complete(self, prompt: str) -> ModelResponse:
        body = {
            "model": self.model,
            "input": [
                {
                    "role": "system",
                    "content": [
                        {
                            "type": "input_text",
                            "text": self.system_prompt,
                        }
                    ],
                },
                {"role": "user", "content": [{"type": "input_text", "text": prompt}]},
            ],
            "text": {"format": {"type": "json_object"}},
            "temperature": 0,
            "max_output_tokens": self.max_output_tokens,
        }
        request = urllib.request.Request(
            f"{self.base_url}/responses",
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.load(response)
                break
            except urllib.error.HTTPError as error:
                if (
                    error.code not in {408, 409, 429, 500, 502, 503, 504}
                    or attempt >= self.max_retries
                ):
                    raise RuntimeError(
                        f"OpenAI Responses API failed with HTTP {error.code}"
                    ) from error
                retry_after = error.headers.get("Retry-After")
                delay = min(float(retry_after), 30.0) if retry_after else float(2**attempt)
                time.sleep(delay)
            except urllib.error.URLError as error:
                if attempt >= self.max_retries:
                    raise RuntimeError("OpenAI Responses API request failed") from error
                time.sleep(float(2**attempt))
        else:  # pragma: no cover - the loop either returns or raises
            raise RuntimeError("OpenAI Responses API request did not complete")

        text = payload.get("output_text")
        if not text:
            output = payload.get("output", [])
            text = "".join(
                str(content.get("text", ""))
                for item in output
                for content in item.get("content", [])
                if isinstance(content, dict)
            )
        if not text:
            raise RuntimeError("OpenAI Responses API returned no output text")
        return ModelResponse(
            text=str(text),
            model=payload.get("model"),
            usage=payload.get("usage"),
        )


class OllamaChatClient:
    """Small stdlib client for a local Ollama chat server."""

    reasoner = "ollama_chat_v1"

    def __init__(
        self,
        model: str = "qwen3:8b",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 180.0,
        system_prompt: str | None = None,
        max_output_tokens: int = 32,
    ) -> None:
        if not model.strip():
            raise ValueError("model must not be empty")
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.system_prompt = system_prompt or (
            "Answer the user's question using only the supplied memory. "
            "Return a JSON object with one string field named answer. "
            "The value must be exactly one supplied choice."
        )
        self.max_output_tokens = max_output_tokens

    def complete(self, prompt: str) -> ModelResponse:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": prompt},
            ],
            "format": "json",
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "num_predict": self.max_output_tokens},
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"Ollama chat API failed with HTTP {error.code}") from error
        except urllib.error.URLError as error:
            raise RuntimeError("Ollama chat API request failed") from error

        message = payload.get("message", {})
        text = message.get("content") if isinstance(message, dict) else None
        if not text:
            raise RuntimeError("Ollama chat API returned no output text")
        usage = {
            key: payload[key]
            for key in ("prompt_eval_count", "eval_count", "total_duration")
            if key in payload
        }
        return ModelResponse(text=str(text), model=payload.get("model"), usage=usage)


def parse_model_answer(text: str, choices: list[str]) -> str | None:
    """Extract one exact choice, rejecting ambiguous or unsupported output."""

    value: Any = text.strip()
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("answer"), str):
        value = parsed["answer"]

    collapsed = " ".join(str(value).split()).strip("`'\".,:; ")
    by_lower = {choice.casefold(): choice for choice in choices}
    exact = by_lower.get(collapsed.casefold())
    if exact is not None:
        return exact

    matches = {
        choice
        for choice in choices
        if re.search(rf"(?<!\w){re.escape(choice)}(?!\w)", text, flags=re.IGNORECASE)
    }
    return next(iter(matches)) if len(matches) == 1 else None


def evaluate_phase2_llm(
    worlds: list[EgoWorld],
    split_questions: dict[str, list[BenchmarkQuestion]],
    config: dict[str, Any],
    client: CompletionClient,
    experiment_id: str,
    architectures: tuple[str, ...] = ARCHITECTURES,
    question_limit_per_split: int | None = None,
    redact_derived_values: bool = False,
) -> list[ExperimentResult]:
    """Evaluate identical prompts with one fixed downstream model."""

    if question_limit_per_split is not None and question_limit_per_split < 1:
        raise ValueError("question_limit_per_split must be positive")
    world_by_id = {world.world_id: world for world in worlds}
    questions_by_world: dict[str, list[tuple[str, BenchmarkQuestion]]] = defaultdict(list)
    for split, questions in sorted(split_questions.items()):
        for question in questions:
            if question.world_id not in world_by_id:
                raise AssertionError(f"missing world for {question.question_id}")
            questions_by_world[question.world_id].append((split, question))

    results: list[ExperimentResult] = []
    for architecture in architectures:
        seen_by_split: defaultdict[str, int] = defaultdict(int)
        for world_id in sorted(questions_by_world):
            world = world_by_id[world_id]
            documents = build_memory(world, architecture, redact_derived_values)
            retriever = _Retriever(documents, architecture, config)
            for split, question in questions_by_world[world_id]:
                if (
                    question_limit_per_split is not None
                    and seen_by_split[split] >= question_limit_per_split
                ):
                    continue
                seen_by_split[split] += 1
                query = f"{question.question} Choices: {' '.join(question.candidate_answers)}"
                retrieved = retriever.retrieve(query)
                prompt = _render_prompt(question, retrieved)
                started = perf_counter()
                response = client.complete(prompt)
                latency_ms = (perf_counter() - started) * 1000.0
                predicted = parse_model_answer(response.text, question.candidate_answers)
                metadata: dict[str, Any] = {
                    "split": split,
                    "question_type": question.question_type,
                    "target_domain": question.target_domain,
                    "retrieval_method": architecture
                    if architecture in {"bm25", "dense_rag"}
                    else "all_documents",
                    "retrieved_document_count": len(retrieved),
                    "retrieved_document_ids": [
                        document.document_id for document in retrieved[:20]
                    ],
                    "retrieved_document_ids_truncated": len(retrieved) > 20,
                    "evidence_recall": _evidence_recall(question, retrieved),
                    "reasoner": "openai_responses_v1",
                    "provider": "openai",
                    "model": client.model,
                    "response_model": response.model,
                    "response_parse": "exact_choice" if predicted is not None else "unparsed",
                    "response_sha256": hashlib.sha256(
                        response.text.encode("utf-8")
                    ).hexdigest(),
                    "response_preview": response.text[:500],
                    "usage": response.usage,
                    "prompt_template": (
                        "phase2_v1_label_blind" if redact_derived_values else "phase2_v1"
                    ),
                    "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    "prompt_char_count": len(prompt),
                    "redact_derived_values": redact_derived_values,
                }
                if question.metadata.get("counterfactual_pair_id"):
                    metadata["counterfactual_pair_id"] = question.metadata[
                        "counterfactual_pair_id"
                    ]
                results.append(
                    ExperimentResult(
                        experiment_id=experiment_id,
                        question_id=question.question_id,
                        architecture=architecture,
                        answer=predicted,
                        score=float(predicted == question.answer),
                        latency_ms=latency_ms,
                        metadata=metadata,
                    )
                )
    return results


def summarize_phase2_llm(
    results: list[ExperimentResult],
    split_questions: dict[str, list[BenchmarkQuestion]],
    model: str,
    redact_derived_values: bool = False,
    reasoner: str = "openai_responses_v1",
) -> dict[str, Any]:
    """Attach model provenance to the shared Phase II summary."""

    from scg.experiments.phase2 import summarize_phase2

    evaluated_ids = {result.question_id for result in results}
    evaluated_questions = {
        split: [question for question in questions if question.question_id in evaluated_ids]
        for split, questions in split_questions.items()
    }
    stats = summarize_phase2(results, evaluated_questions)
    stats.update(
        {
            "reasoner": reasoner,
            "llm_status": "run",
            "llm_model": model,
            "redact_derived_values": redact_derived_values,
            "llm_note": "Opt-in OpenAI Responses API run; model is recorded for reproducibility.",
        }
    )
    return stats


def phase2_llm_markdown(stats: dict[str, Any], run_id: str) -> str:
    lines = [
        "# Phase II model-backed memory baselines",
        "",
        f"- Run: `{run_id}`",
        f"- Model: `{stats['llm_model']}`",
        f"- Questions: {stats['question_count']}",
        "- Reasoner: `openai_responses_v1`",
        f"- Derived SCG values redacted: `{stats.get('redact_derived_values', False)}`",
        "",
        "| Architecture | Accuracy | Non-abstention | Abstention | Evidence recall | Mean docs |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for architecture in ARCHITECTURES:
        values = stats["architectures"][architecture]
        lines.append(
            f"| {architecture} | {values['accuracy']:.1%} | "
            f"{values['non_abstention_accuracy']:.1%} | "
            f"{values['abstention_question_accuracy']:.1%} | "
            f"{values['mean_evidence_recall']:.1%} | "
            f"{values['mean_retrieved_documents']:.1f} |"
        )
    lines.extend(
        [
            "",
            "This is a model-backed gate, not a claim that the representation is causal or that "
            "one model run establishes a paper result.",
            "",
        ]
    )
    return "\n".join(lines)
