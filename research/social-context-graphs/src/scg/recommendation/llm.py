"""Optional cached LLM reranking over a bounded candidate set."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from time import perf_counter

from scg.experiments.model_backed import CompletionClient, ModelResponse, OpenAIResponsesClient
from scg.recommendation.engine import (
    CANDIDATE_SAMPLINGS,
    RecommendationEngine,
    UserSplit,
    build_candidates,
)
from scg.recommendation.evaluation import RecommendationRecord, training_popularity
from scg.schema import CanonicalDataset


class ResponseCache:
    """Persistent request/response cache keyed by model and exact prompt."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path)
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS responses ("
            "request_key TEXT PRIMARY KEY, text TEXT NOT NULL, model TEXT, usage TEXT)"
        )
        self.connection.commit()

    def get(self, request_key: str) -> ModelResponse | None:
        row = self.connection.execute(
            "SELECT text, model, usage FROM responses WHERE request_key = ?", (request_key,)
        ).fetchone()
        if row is None:
            return None
        return ModelResponse(
            text=str(row[0]),
            model=row[1],
            usage=json.loads(row[2]) if row[2] else None,
        )

    def put(self, request_key: str, response: ModelResponse) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO responses(request_key, text, model, usage) VALUES (?, ?, ?, ?)",
            (request_key, response.text, response.model, json.dumps(response.usage or {})),
        )
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()


def parse_ranking(text: str, candidate_ids: list[str]) -> list[str] | None:
    """Accept only a JSON ranking containing known, unique candidate IDs."""

    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return None
    ranking = value.get("ranking") if isinstance(value, dict) else None
    if not isinstance(ranking, list):
        return None
    known = set(candidate_ids)
    result: list[str] = []
    for item_id in ranking:
        if isinstance(item_id, str) and item_id in known and item_id not in result:
            result.append(item_id)
    return result or None


def _item_label(dataset: CanonicalDataset, item_id: str) -> str:
    item = next(item for item in dataset.items if item.item_id == item_id)
    name = item.metadata.get("name") or item.metadata.get("title") or item_id
    categories = ", ".join(item.categories) or item.domain_id
    return f"{item_id} | {name} | categories: {categories}"


def _history_text(dataset: CanonicalDataset, split: UserSplit, limit: int = 10) -> str:
    interactions = list(reversed(split.train[-limit:]))
    if not interactions:
        return "(no prior interactions)"
    return "\n".join(
        f"- {_item_label(dataset, item.item_id)} | rating: {item.rating:.2f}"
        + (f" | review: {item.review_text[:280]}" if item.review_text else "")
        for item in interactions
    )


def _social_text(
    dataset: CanonicalDataset,
    engine: RecommendationEngine,
    user_id: str,
    context_users: list[str],
    limit: int = 5,
) -> str:
    lines: list[str] = []
    user_by_id = {user.user_id: user for user in dataset.users}
    for neighbor_id in context_users:
        neighbor = user_by_id.get(neighbor_id)
        if neighbor is None:
            continue
        relationships = [
            relationship
            for relationship in dataset.relationships
            if (
                relationship.source_user_id == user_id
                and relationship.target_user_id == neighbor_id
            )
            or (
                not relationship.directed
                and relationship.source_user_id == neighbor_id
                and relationship.target_user_id == user_id
            )
        ]
        relationship_text = ", ".join(
            f"{relationship.relationship_type}"
            + (
                f" strength={relationship.relationship_strength:.2f}"
                if relationship.relationship_strength is not None
                else ""
            )
            for relationship in relationships
        ) or "social relationship"
        lines.append(f"- USER {neighbor_id} | relationship: {relationship_text}")
        for item_id, rating in list(engine.ratings.get(neighbor_id, {}).items())[:limit]:
            lines.append(f"  - {_item_label(dataset, item_id)} | rating: {rating:.2f}")
    return "\n".join(lines) if lines else "(no social context)"


def build_prompt(
    dataset: CanonicalDataset,
    split: UserSplit,
    engine: RecommendationEngine,
    candidates: list[str],
    context_users: list[str],
    template_path: Path,
) -> str:
    template = template_path.read_text(encoding="utf-8")
    user = next(user for user in dataset.users if user.user_id == split.user_id)
    profile = user.profile_text or user.metadata.get("name") or "(no profile metadata)"
    candidate_text = "\n".join(f"- {_item_label(dataset, item_id)}" for item_id in candidates)
    return template.format(
        user_profile=profile,
        history=_history_text(dataset, split),
        social_context=_social_text(dataset, engine, split.user_id, context_users),
        candidates=candidate_text,
    )


def rerank_recommendations(
    dataset: CanonicalDataset,
    splits: dict[str, UserSplit],
    engine: RecommendationEngine,
    client: CompletionClient,
    cache: ResponseCache,
    template_path: Path,
    base_method: str = "relationship_aware",
    candidate_count: int = 50,
    top_n: int = 20,
    seed: int = 42,
    user_ids: list[str] | None = None,
    negative_sampling: str = "popularity",
) -> list[RecommendationRecord]:
    """Rerank deterministic candidates with cached, bounded LLM calls."""

    if top_n < 1:
        raise ValueError("top_n must be positive")
    if negative_sampling not in CANDIDATE_SAMPLINGS:
        raise ValueError(f"Unsupported negative sampling: {negative_sampling}")
    selected = sorted(user_ids or splits)
    records: list[RecommendationRecord] = []
    train_popularity = training_popularity(splits)
    for user_id in selected:
        split = splits[user_id]
        candidates = build_candidates(
            dataset,
            split,
            candidate_count,
            seed,
            dict(train_popularity),
            negative_sampling=negative_sampling,
        )
        base_scores, context = engine.score_candidates(user_id, candidates, base_method)
        base_ranked = sorted(candidates, key=lambda item_id: (-base_scores[item_id], item_id))
        rerank_candidates = base_ranked[: min(top_n, len(base_ranked))]
        context_users = context.get("context_users")
        context_users = context_users if isinstance(context_users, list) else []
        prompt = build_prompt(
            dataset,
            split,
            engine,
            rerank_candidates,
            context_users,
            template_path,
        )
        request_key = hashlib.sha256(
            f"{client.model}\n{prompt}".encode()
        ).hexdigest()
        response = cache.get(request_key)
        cache_hit = response is not None
        started = perf_counter()
        if response is None:
            response = client.complete(prompt)
            cache.put(request_key, response)
        latency_ms = (perf_counter() - started) * 1000.0
        parsed_ranking = parse_ranking(response.text, rerank_candidates)
        ranking = parsed_ranking or rerank_candidates
        ranked = tuple(ranking + [item_id for item_id in base_ranked if item_id not in ranking])
        records.append(
            RecommendationRecord(
                dataset=dataset.dataset_id,
                method=f"{base_method}+llm",
                user_id=user_id,
                target_item_id=split.test.item_id,
                train_interaction_count=len(split.train),
                candidate_count=len(candidates),
                ranked_item_ids=ranked,
                scores=base_scores,
                context_user_count=(
                    len(context_users) if context_users else context.get("context_user_count")
                ),
                metadata={
                    "model_fit_scope": "train_only",
                    "candidate_popularity_scope": (
                        "train_only" if negative_sampling == "popularity" else "not_used"
                    ),
                    "negative_sampling": negative_sampling,
                    "model": client.model,
                    "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    "request_key": request_key,
                    "template": template_path.name,
                    "cache_hit": cache_hit,
                    "latency_ms": latency_ms,
                    "response_model": response.model,
                    "response_usage": response.usage,
                    "response_parse": "ranking" if parsed_ranking else "fallback",
                },
            )
        )
    return records


def recommendation_client(api_key: str, model: str) -> OpenAIResponsesClient:
    return OpenAIResponsesClient(
        api_key=api_key,
        model=model,
        system_prompt=(
            "Rank the supplied recommendation candidates using only the supplied context. "
            "Return a JSON object with a ranking array of candidate IDs from best to worst."
        ),
        max_output_tokens=256,
    )
