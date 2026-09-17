"""Provider-neutral model requests, routing, escalation, and accounting.

The application only sees :class:`ModelRequest` and :class:`ModelResponse`.
Provider SDK response objects stay inside their adapters.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from base64 import b64encode
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from time import monotonic
from typing import Any, Protocol

import httpx

from .evaluation_budget import (
    EvaluationBudgetError,
    invoke_with_evaluation_budget,
    model_cost,
    model_cost_status,
)
from .execution_trace import record_trace, traced_execution


class ModelTier(StrEnum):
    FAST = "fast"
    BALANCED = "balanced"
    REASONING = "reasoning"


class ModelTask(StrEnum):
    CLASSIFICATION = "classification"
    MEMORY_EXTRACTION = "memory_extraction"
    RESERVATION_EXTRACTION = "reservation_extraction"
    FORMATTING = "formatting"
    SUMMARIZATION = "summarization"
    SIMPLE_TRAVEL = "simple_travel"
    ITINERARY_PLANNING = "itinerary_planning"
    RECOMMENDATION_RESEARCH = "recommendation_research"
    DISRUPTION_REPLANNING = "disruption_replanning"
    GROUP_COORDINATION = "group_coordination"


@dataclass(frozen=True, slots=True)
class TaskComplexity:
    """Deterministic routing evidence, never a model's self-reported confidence."""

    task_type: str
    complexity_score: float
    constraint_count: int = 0
    dependency_count: int = 0
    anticipated_tool_count: int = 0
    traveler_count: int = 0
    city_count: int = 0
    ambiguity: float = 0.0
    failure_recovery_required: bool = False
    recommended_model_tier: ModelTier = ModelTier.FAST
    reasons: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "task_type": self.task_type,
            "complexity_score": self.complexity_score,
            "constraint_count": self.constraint_count,
            "dependency_count": self.dependency_count,
            "anticipated_tool_count": self.anticipated_tool_count,
            "traveler_count": self.traveler_count,
            "city_count": self.city_count,
            "ambiguity": self.ambiguity,
            "failure_recovery_required": self.failure_recovery_required,
            "recommended_model_tier": self.recommended_model_tier.value,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True, slots=True)
class ModelRequest:
    messages: Any
    task_type: str
    response_schema: Any | None = None
    tool_definitions: Sequence[Mapping[str, Any]] = ()
    tool_choice: Any | None = None
    max_output_tokens: int | None = None
    reasoning_effort: str | None = None
    latency_requirement_ms: int | None = None
    cost_sensitive: bool = True
    metadata: Mapping[str, Any] = field(default_factory=dict)
    complexity: TaskComplexity | None = None
    provider_override: ModelProvider | None = None


@dataclass(slots=True)
class ModelResponse:
    provider: str
    model: str
    tier: ModelTier
    text: str = ""
    structured_output: Any | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    finish_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    estimated_cost: Decimal = Decimal("0")
    latency_ms: int = 0
    provider_request_id: str | None = None
    error: str | None = None
    retry_count: int = 0
    escalation_count: int = 0
    escalation_reasons: list[str] = field(default_factory=list)
    provider_metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class ModelProvider(Protocol):
    name: str
    model: str

    async def generate(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse: ...

    async def generate_structured(
        self, request: ModelRequest, *, tier: ModelTier
    ) -> ModelResponse: ...

    async def stream(
        self, request: ModelRequest, *, tier: ModelTier
    ) -> AsyncIterator[ModelResponse]: ...

    def get_usage(self, response: ModelResponse) -> Mapping[str, int]: ...

    def normalize_response(self, response: ModelResponse, *, tier: ModelTier) -> ModelResponse: ...

    def supports_tools(self) -> bool: ...

    def supports_reasoning(self) -> bool: ...

    def capabilities(self) -> Mapping[str, bool]: ...

    async def aclose(self) -> None: ...


def _usage(source: Any) -> tuple[int, int, int]:
    value = getattr(source, "usage_metadata", None) or getattr(source, "usage", None) or {}
    if isinstance(value, Mapping):
        get = value.get
    else:

        def get(key, default=0):
            return getattr(value, key, default)

    input_tokens = get("input_tokens", get("prompt_tokens", 0))
    output_tokens = get("output_tokens", get("completion_tokens", 0))
    cached = get("cached_tokens", 0)
    details = get("input_token_details", None)
    if isinstance(details, Mapping):
        cached = details.get("cached_tokens", cached)
    return tuple(max(int(value or 0), 0) for value in (input_tokens, output_tokens, cached))


def _usage_available(source: Any) -> bool:
    for value in (
        getattr(source, "usage_metadata", None),
        getattr(source, "usage", None),
    ):
        if value is None:
            continue
        if isinstance(value, Mapping):
            if ("input_tokens" in value or "prompt_tokens" in value) and (
                "output_tokens" in value or "completion_tokens" in value
            ):
                return True
            continue
        if all(hasattr(value, name) for name in ("input_tokens", "output_tokens")):
            return True
        if all(hasattr(value, name) for name in ("prompt_tokens", "completion_tokens")):
            return True
    return False


def _content(value: Any) -> str:
    content = getattr(value, "content", value)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text", "")) for block in content if isinstance(block, Mapping)
        )
    return "" if content is None else str(content)


def _openai_messages(messages: Any) -> list[dict[str, Any]]:
    values = (
        messages
        if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes))
        else [messages]
    )
    result = []
    for value in values:
        if isinstance(value, Mapping):
            result.append(dict(value))
            continue
        if isinstance(value, (tuple, list)) and len(value) == 2:
            role, content = value
        else:
            role, content = "user", value
        result.append(
            {
                "role": {"human": "user", "ai": "assistant"}.get(str(role), str(role)),
                "content": _content(content),
            }
        )
    return result


def _cost(model: str, input_tokens: int, output_tokens: int, cached_tokens: int) -> Decimal:
    """Keep the legacy numeric field while exposing unknown pricing explicitly."""

    return model_cost(model, input_tokens, output_tokens, cached_tokens) or Decimal("0")


class LangChainProvider:
    """Adapter for the existing LangChain chat model seam."""

    def __init__(self, model: Any, *, name: str, model_id: str) -> None:
        self.model = model
        self.name = name
        self.model_id = model_id

    async def generate(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse:
        started = monotonic()
        result = await self.model.ainvoke(request.messages)
        input_tokens, output_tokens, cached_tokens = _usage(result)
        return ModelResponse(
            provider=self.name,
            model=self.model_id,
            tier=tier,
            text=_content(result),
            tool_calls=[dict(call) for call in getattr(result, "tool_calls", []) or []],
            finish_reason=getattr(result, "response_metadata", {}).get("finish_reason"),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            estimated_cost=_cost(self.model_id, input_tokens, output_tokens, cached_tokens),
            latency_ms=round((monotonic() - started) * 1000),
            provider_request_id=(getattr(result, "response_metadata", {}) or {}).get("id"),
            provider_metadata={
                "cost_status": model_cost_status(self.model_id),
                "usage_available": _usage_available(result),
            },
        )

    async def generate_structured(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse:
        if request.response_schema is None:
            raise ValueError("structured model requests require response_schema")
        runner = self.model.with_structured_output(request.response_schema, include_raw=True)
        started = monotonic()
        result = await runner.ainvoke(request.messages)
        parsed = result.get("parsed") if isinstance(result, Mapping) else result
        raw = result.get("raw") if isinstance(result, Mapping) else result
        input_tokens, output_tokens, cached_tokens = _usage(raw)
        return ModelResponse(
            provider=self.name,
            model=self.model_id,
            tier=tier,
            text=_content(raw),
            structured_output=parsed,
            tool_calls=[dict(call) for call in getattr(raw, "tool_calls", []) or []],
            finish_reason=(getattr(raw, "response_metadata", {}) or {}).get("finish_reason"),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            estimated_cost=_cost(self.model_id, input_tokens, output_tokens, cached_tokens),
            latency_ms=round((monotonic() - started) * 1000),
            provider_request_id=(getattr(raw, "response_metadata", {}) or {}).get("id"),
            provider_metadata={
                "cost_status": model_cost_status(self.model_id),
                "usage_available": _usage_available(raw),
            },
        )

    async def stream(
        self, request: ModelRequest, *, tier: ModelTier
    ) -> AsyncIterator[ModelResponse]:
        yield await self.generate(request, tier=tier)

    def get_usage(self, response: ModelResponse) -> Mapping[str, int]:
        return _normalized_usage(response)

    def normalize_response(self, response: ModelResponse, *, tier: ModelTier) -> ModelResponse:
        response.tier = tier
        return response

    def supports_tools(self) -> bool:
        return callable(getattr(self.model, "bind_tools", None))

    def supports_reasoning(self) -> bool:
        return False

    def capabilities(self) -> Mapping[str, bool]:
        return {"tools": self.supports_tools(), "structured_output": True, "reasoning": False}

    async def aclose(self) -> None:
        close = getattr(self.model, "aclose", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result


class OllamaProvider:
    """Small local Ollama adapter; it never sends data off the host."""

    name = "ollama"

    def __init__(
        self,
        model: str,
        *,
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 20,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None

    @staticmethod
    def _messages(messages: Any) -> list[dict[str, str]]:
        values = (
            messages
            if isinstance(messages, Sequence) and not isinstance(messages, (str, bytes))
            else [messages]
        )
        result = []
        for value in values:
            if isinstance(value, Mapping):
                role = value.get("role", "user")
                content = value.get("content", "")
            elif isinstance(value, (tuple, list)) and len(value) == 2:
                role, content = value
            else:
                role, content = "user", value
            result.append(
                {
                    "role": {"human": "user", "ai": "assistant"}.get(str(role), str(role)),
                    "content": _content(content),
                }
            )
        return result

    async def _request(self, request: ModelRequest, *, schema: Any | None = None) -> ModelResponse:
        started = monotonic()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(request.messages),
            "stream": False,
            "options": {"temperature": 0},
        }
        if request.max_output_tokens is not None:
            payload["options"]["num_predict"] = request.max_output_tokens
        if schema is not None:
            payload["format"] = schema.model_json_schema()
        try:
            response = await self.client.post(f"{self.base_url}/api/chat", json=payload)
            response.raise_for_status()
            body = response.json()
        except Exception as exc:
            return ModelResponse(
                provider=self.name,
                model=self.model,
                tier=ModelTier.FAST,
                latency_ms=round((monotonic() - started) * 1000),
                error=f"ollama_unavailable: {type(exc).__name__}",
                provider_metadata={"local": True, "cost_status": "not_applicable"},
            )
        message = body.get("message", {}) if isinstance(body, Mapping) else {}
        text = str(message.get("content") or "") if isinstance(message, Mapping) else ""
        input_tokens = int(body.get("prompt_eval_count") or 0) if isinstance(body, Mapping) else 0
        output_tokens = int(body.get("eval_count") or 0) if isinstance(body, Mapping) else 0
        result = ModelResponse(
            provider=self.name,
            model=self.model,
            tier=ModelTier.FAST,
            text=text,
            input_tokens=max(input_tokens, 0),
            output_tokens=max(output_tokens, 0),
            latency_ms=round((monotonic() - started) * 1000),
            provider_request_id=str(body.get("created_at") or "") or None
            if isinstance(body, Mapping)
            else None,
            provider_metadata={
                "local": True,
                "base_url": self.base_url,
                "cost_status": "not_applicable",
                "usage_available": (
                    isinstance(body, Mapping)
                    and "prompt_eval_count" in body
                    and "eval_count" in body
                ),
            },
        )
        if schema is not None:
            try:
                value = text.strip()
                if value.startswith("```"):
                    value = value.strip("`").removeprefix("json").strip()
                result.structured_output = schema.model_validate(json.loads(value))
            except Exception as exc:
                result.error = f"ollama_invalid_structured_output: {type(exc).__name__}"
        return result

    async def generate(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse:
        result = await self._request(request)
        result.tier = tier
        return result

    async def generate_structured(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse:
        if request.response_schema is None:
            raise ValueError("structured model requests require response_schema")
        result = await self._request(request, schema=request.response_schema)
        result.tier = tier
        return result

    async def stream(
        self, request: ModelRequest, *, tier: ModelTier
    ) -> AsyncIterator[ModelResponse]:
        yield await self.generate(request, tier=tier)

    def get_usage(self, response: ModelResponse) -> Mapping[str, int]:
        return _normalized_usage(response)

    def normalize_response(self, response: ModelResponse, *, tier: ModelTier) -> ModelResponse:
        response.tier = tier
        return response

    def supports_tools(self) -> bool:
        return False

    def supports_reasoning(self) -> bool:
        return False

    def capabilities(self) -> Mapping[str, bool]:
        return {"tools": False, "structured_output": True, "reasoning": False}

    async def health(self) -> dict[str, Any]:
        try:
            response = await self.client.get(f"{self.base_url}/api/tags")
            response.raise_for_status()
            body = response.json()
            models = body.get("models", []) if isinstance(body, Mapping) else []
            names = [str(item.get("name")) for item in models if isinstance(item, Mapping)]
            model_available = any(
                name == self.model or name.split(":", 1)[0] == self.model for name in names
            )
            return {
                "available": True,
                "model": self.model,
                "model_available": model_available,
                "models": names,
            }
        except Exception as exc:
            return {
                "available": False,
                "model": self.model,
                "error": f"{type(exc).__name__}",
            }

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()


class OpenAIProvider:
    """OpenAI Responses adapter; no OpenAI response object leaves this module."""

    name = "openai"

    def __init__(self, client: Any, model: str) -> None:
        self.client = client
        self.model = model

    async def generate(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse:
        async def invoke(bounded_request: ModelRequest) -> ModelResponse:
            return await self._generate(bounded_request, tier=tier)

        return await invoke_with_evaluation_budget(self, request, invoke)

    async def _generate(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse:
        started = monotonic()
        options: dict[str, Any] = {
            "model": self.model,
            "input": _openai_messages(request.messages),
            "store": False,
        }
        if request.tool_definitions:
            options["tools"] = list(request.tool_definitions)
        if request.tool_choice is not None:
            options["tool_choice"] = request.tool_choice
        if request.max_output_tokens is not None:
            options["max_output_tokens"] = request.max_output_tokens
        if request.reasoning_effort is not None:
            options["reasoning"] = {"effort": request.reasoning_effort}
        call = self.client.responses.create(**options)
        result = (
            await asyncio.wait_for(call, timeout=request.latency_requirement_ms / 1000)
            if request.latency_requirement_ms
            else await call
        )
        input_tokens, output_tokens, cached_tokens = _usage(result)
        return ModelResponse(
            provider=self.name,
            model=self.model,
            tier=tier,
            text=str(getattr(result, "output_text", "") or ""),
            tool_calls=_response_tool_calls(result),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            estimated_cost=_cost(self.model, input_tokens, output_tokens, cached_tokens),
            latency_ms=round((monotonic() - started) * 1000),
            provider_request_id=getattr(result, "id", None),
            provider_metadata={
                "cost_status": model_cost_status(self.model),
                "usage_available": _usage_available(result),
            },
        )

    async def generate_structured(self, request: ModelRequest, *, tier: ModelTier) -> ModelResponse:
        async def invoke(bounded_request: ModelRequest) -> ModelResponse:
            return await self._generate_structured(bounded_request, tier=tier)

        return await invoke_with_evaluation_budget(self, request, invoke)

    async def _generate_structured(
        self, request: ModelRequest, *, tier: ModelTier
    ) -> ModelResponse:
        if request.response_schema is None:
            raise ValueError("structured model requests require response_schema")
        started = monotonic()
        options = dict(request.metadata)
        parse_options: dict[str, Any] = {
            "model": self.model,
            "store": False,
            "text_format": request.response_schema,
            "input": _openai_messages(request.messages),
        }
        if request.tool_definitions:
            parse_options["tools"] = list(request.tool_definitions)
        if request.tool_choice is not None:
            parse_options["tool_choice"] = request.tool_choice
        for key in ("max_tool_calls", "include"):
            if options.get(key) is not None:
                parse_options[key] = options[key]
        if request.max_output_tokens is not None:
            parse_options["max_output_tokens"] = request.max_output_tokens
        if request.reasoning_effort is not None:
            parse_options["reasoning"] = {"effort": request.reasoning_effort}
        call = self.client.responses.parse(**parse_options)
        result = (
            await asyncio.wait_for(call, timeout=request.latency_requirement_ms / 1000)
            if request.latency_requirement_ms
            else await call
        )
        input_tokens, output_tokens, cached_tokens = _usage(result)
        sources = _response_sources(result)
        return ModelResponse(
            provider=self.name,
            model=self.model,
            tier=tier,
            text=str(getattr(result, "output_text", "") or ""),
            structured_output=getattr(result, "output_parsed", None),
            tool_calls=_response_tool_calls(result),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            estimated_cost=_cost(self.model, input_tokens, output_tokens, cached_tokens),
            latency_ms=round((monotonic() - started) * 1000),
            provider_request_id=getattr(result, "id", None),
            provider_metadata={
                "source_urls": sources,
                "cost_status": model_cost_status(self.model),
                "usage_available": _usage_available(result),
            },
        )

    def supports_tools(self) -> bool:
        return True

    def supports_reasoning(self) -> bool:
        return True

    def capabilities(self) -> Mapping[str, bool]:
        return {"tools": True, "structured_output": True, "reasoning": True}

    async def aclose(self) -> None:
        await self.client.close()

    async def stream(
        self, request: ModelRequest, *, tier: ModelTier
    ) -> AsyncIterator[ModelResponse]:
        yield await self.generate(request, tier=tier)

    def get_usage(self, response: ModelResponse) -> Mapping[str, int]:
        return _normalized_usage(response)

    def normalize_response(self, response: ModelResponse, *, tier: ModelTier) -> ModelResponse:
        response.tier = tier
        return response


class RoutedVisionTextModel:
    """Use the provider-neutral router for the rare OCR fallback path."""

    def __init__(self, router: ModelRouter) -> None:
        self.router = router

    async def extract_text(self, content: bytes, *, filename: str, content_type: str) -> str:
        media_type = content_type.partition(";")[0]
        encoded = b64encode(content).decode("ascii")
        response = await self.router.generate(
            ModelRequest(
                messages=[
                    (
                        "system",
                        "Transcribe all visible travel-document text exactly. "
                        "Do not infer missing values.",
                    ),
                    (
                        "human",
                        [
                            {"type": "text", "text": f"Transcribe {filename}."},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{media_type};base64,{encoded}"},
                            },
                        ],
                    ),
                ],
                task_type=ModelTask.RESERVATION_EXTRACTION.value,
                metadata={"attachment_filename": filename},
                latency_requirement_ms=30_000,
            )
        )
        if not response.text.strip():
            raise ValueError("vision fallback returned no text")
        return response.text


def _response_sources(response: Any) -> list[str]:
    sources: set[str] = set()
    for output in getattr(response, "output", []) or []:
        action = getattr(output, "action", None)
        for source in getattr(action, "sources", []) or []:
            url = source.get("url") if isinstance(source, Mapping) else getattr(source, "url", None)
            if url:
                sources.add(str(url))
        for content in getattr(output, "content", []) or []:
            for annotation in getattr(content, "annotations", []) or []:
                url = getattr(annotation, "url", None)
                if url:
                    sources.add(str(url))
    return sorted(sources)


def _response_tool_calls(response: Any) -> list[dict[str, Any]]:
    calls = []
    for output in getattr(response, "output", []) or []:
        kind = getattr(output, "type", None)
        if not kind or not str(kind).endswith("_call"):
            continue
        value: dict[str, Any] = {"type": str(kind)}
        for key in ("id", "call_id", "name", "arguments", "status"):
            item = getattr(output, key, None)
            if item is not None:
                value[key] = item
        calls.append(value)
    return calls


def _normalized_usage(response: ModelResponse) -> Mapping[str, int]:
    return {
        "input_tokens": response.input_tokens,
        "output_tokens": response.output_tokens,
        "cached_tokens": response.cached_tokens,
        "total_tokens": response.total_tokens,
    }


Observer = Callable[
    [ModelRequest, ModelResponse | None, "RoutingDecision", Exception | None], Awaitable[None]
]


@dataclass(frozen=True, slots=True)
class RoutingDecision:
    complexity: TaskComplexity
    initial_tier: ModelTier
    attempted_tiers: tuple[ModelTier, ...] = ()
    final_tier: ModelTier | None = None
    escalation_reasons: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "complexity": self.complexity.as_dict(),
            "initial_tier": self.initial_tier.value,
            "attempted_tiers": [tier.value for tier in self.attempted_tiers],
            "final_tier": self.final_tier.value if self.final_tier else None,
            "escalation_reasons": list(self.escalation_reasons),
        }


class ModelRoutingError(RuntimeError):
    """All configured model tiers failed verification or invocation."""

    def __init__(self, message: str, *, attempts: Sequence[ModelResponse]) -> None:
        super().__init__(message)
        self.attempts = tuple(attempts)


class ModelRouter:
    """Route by deterministic task evidence and escalate only after failure."""

    VERSION = "router-v1"

    def __init__(
        self,
        providers: Mapping[ModelTier, ModelProvider],
        *,
        observer: Observer | None = None,
    ) -> None:
        self.providers = dict(providers)
        self.observer = observer

    def complexity(self, request: ModelRequest) -> TaskComplexity:
        metadata = request.metadata
        task = str(request.task_type)
        constraint_count = max(int(metadata.get("constraint_count", 0) or 0), 0)
        dependency_count = max(int(metadata.get("dependency_count", 0) or 0), 0)
        tools = max(
            int(metadata.get("anticipated_tool_count", len(request.tool_definitions)) or 0),
            0,
        )
        travelers = max(int(metadata.get("traveler_count", 0) or 0), 0)
        cities = max(int(metadata.get("city_count", 0) or 0), 0)
        ambiguity = min(max(float(metadata.get("ambiguity", 0) or 0), 0.0), 1.0)
        recovery = bool(metadata.get("failure_recovery_required", False))
        reasons: list[str] = []
        if constraint_count > 3:
            reasons.append("many_constraints")
        if dependency_count > 2:
            reasons.append("downstream_dependencies")
        if tools > 2:
            reasons.append("many_tools")
        if travelers > 3:
            reasons.append("group_travel")
        if cities > 2:
            reasons.append("multi_city")
        if ambiguity >= 0.5:
            reasons.append("ambiguous_request")
        if recovery:
            reasons.append("failure_recovery")
        score = min(
            1.0,
            0.1
            + constraint_count * 0.08
            + dependency_count * 0.1
            + tools * 0.08
            + travelers * 0.04
            + cities * 0.08
            + ambiguity * 0.2
            + (0.25 if recovery else 0),
        )
        if (
            task
            in {
                ModelTask.DISRUPTION_REPLANNING,
                ModelTask.GROUP_COORDINATION,
            }
            or recovery
        ):
            tier = ModelTier.REASONING
        elif (
            task
            in {
                ModelTask.ITINERARY_PLANNING,
                ModelTask.RECOMMENDATION_RESEARCH,
            }
            or score >= 0.45
        ):
            tier = ModelTier.BALANCED
        else:
            tier = ModelTier.FAST
        return TaskComplexity(
            task_type=task,
            complexity_score=round(score, 4),
            constraint_count=constraint_count,
            dependency_count=dependency_count,
            anticipated_tool_count=tools,
            traveler_count=travelers,
            city_count=cities,
            ambiguity=ambiguity,
            failure_recovery_required=recovery,
            recommended_model_tier=tier,
            reasons=tuple(reasons),
        )

    def route(self, request: ModelRequest) -> RoutingDecision:
        complexity = request.complexity or self.complexity(request)
        initial = complexity.recommended_model_tier
        if initial not in self.providers:
            initial = next(iter(self.providers), ModelTier.FAST)
        return RoutingDecision(complexity=complexity, initial_tier=initial)

    async def generate_structured(
        self,
        request: ModelRequest,
        *,
        verify: Callable[[ModelResponse], bool | str | Awaitable[bool | str]] | None = None,
        initial_tier: ModelTier | None = None,
    ) -> ModelResponse:
        decision = self.route(request)
        if initial_tier is not None:
            decision = replace(decision, initial_tier=initial_tier)
        return await self._run(request, decision, structured=True, verify=verify)

    async def generate(
        self,
        request: ModelRequest,
        *,
        verify: Callable[[ModelResponse], bool | str | Awaitable[bool | str]] | None = None,
        initial_tier: ModelTier | None = None,
    ) -> ModelResponse:
        decision = self.route(request)
        if initial_tier is not None:
            decision = replace(decision, initial_tier=initial_tier)
        return await self._run(request, decision, structured=False, verify=verify)

    @traced_execution("llm.generate")
    async def _run(
        self,
        request: ModelRequest,
        decision: RoutingDecision,
        *,
        structured: bool,
        verify: Callable[[ModelResponse], bool | str | Awaitable[bool | str]] | None,
    ) -> ModelResponse:
        tiers = _tier_ladder(decision.initial_tier)
        attempts: list[ModelResponse] = []
        reasons: list[str] = []
        attempted: list[ModelTier] = []
        for tier in tiers:
            provider = request.provider_override or self.providers.get(tier)
            if provider is None:
                reasons.append(f"{tier.value}_provider_unavailable")
                continue
            attempted.append(tier)
            started = monotonic()
            response: ModelResponse | None = None
            error: Exception | None = None
            try:

                async def invoke(bounded_request: ModelRequest) -> ModelResponse:
                    call = (
                        provider.generate_structured(bounded_request, tier=tier)
                        if structured
                        else provider.generate(bounded_request, tier=tier)
                    )
                    timeout = bounded_request.latency_requirement_ms
                    return (
                        await asyncio.wait_for(call, timeout=timeout / 1000)
                        if timeout
                        else await call
                    )

                response = await invoke_with_evaluation_budget(provider, request, invoke)
                normalize = getattr(provider, "normalize_response", None)
                if normalize is not None:
                    response = normalize(response, tier=tier)
                reason = await _verify(verify, response)
                if reason is not True:
                    reasons.append(str(reason or "verification_failed"))
                    response.error = str(reason or "verification_failed")
                else:
                    response.escalation_count = len(attempts)
                    response.escalation_reasons = list(reasons)
                    response.latency_ms = max(
                        response.latency_ms, round((monotonic() - started) * 1000)
                    )
                    final = replace(
                        decision,
                        attempted_tiers=tuple(attempted),
                        final_tier=tier,
                        escalation_reasons=tuple(reasons),
                    )
                    await self._observe(request, response, final, None)
                    return response
            except EvaluationBudgetError:
                raise
            except Exception as exc:
                error = exc
                reasons.append(_error_reason(exc))
                response = ModelResponse(
                    provider=provider.name,
                    model=getattr(provider, "model", "unknown"),
                    tier=tier,
                    error=_error_reason(exc),
                    latency_ms=round((monotonic() - started) * 1000),
                )
            assert response is not None
            response.escalation_count = len(attempts)
            response.escalation_reasons = list(reasons)
            attempts.append(response)
            final = replace(
                decision,
                attempted_tiers=tuple(attempted),
                final_tier=tier,
                escalation_reasons=tuple(reasons),
            )
            await self._observe(request, response, final, error)
        raise ModelRoutingError("all model tiers failed", attempts=attempts)

    async def _observe(
        self,
        request: ModelRequest,
        response: ModelResponse,
        decision: RoutingDecision,
        error: Exception | None,
    ) -> None:
        record_trace(
            "llm.result",
            model=response.model,
            prompt_version=str(request.metadata.get("prompt_version", "unversioned")),
            input_tokens=response.input_tokens,
            output_tokens=response.output_tokens,
            cached_tokens=response.cached_tokens,
            estimated_cost=str(response.estimated_cost),
            cost_status=response.provider_metadata.get("cost_status", "unknown"),
            success=error is None and not response.error,
            latency_ms=response.latency_ms,
        )
        if self.observer is not None:
            await self.observer(request, response, decision, error)


def _tier_ladder(initial: ModelTier) -> tuple[ModelTier, ...]:
    order = (ModelTier.FAST, ModelTier.BALANCED, ModelTier.REASONING)
    return order[order.index(initial) :]


async def _verify(
    verify: Callable[[ModelResponse], bool | str | Awaitable[bool | str]] | None,
    response: ModelResponse,
) -> bool | str:
    if response.error:
        return response.error
    if verify is None:
        return True
    value = verify(response)
    return await value if inspect.isawaitable(value) else value


def _error_reason(error: Exception) -> str:
    if isinstance(error, asyncio.TimeoutError):
        return "timeout"
    return type(error).__name__.lower()
