"""Offline Phase II comparison of controlled memory representations."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from time import perf_counter
from typing import Any

import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer

from scg.benchmark.generate import INSUFFICIENT_EVIDENCE
from scg.config import setting
from scg.graph.affinity import canonical_pair, pearson_similarity
from scg.schema import BenchmarkQuestion, EgoWorld, ExperimentResult

ARCHITECTURES = (
    "full_context",
    "bm25",
    "dense_rag",
    "person_summary",
    "generic_knowledge_graph",
    "static_social_graph",
    "social_context_graph",
    "person_summary_plus_social_context_graph",
)
_TOKEN = re.compile(r"[a-z0-9_]+")


@dataclass(frozen=True)
class MemoryDocument:
    """A model-facing memory item plus hidden structured fields for the local scorer."""

    document_id: str
    text: str
    kind: str
    payload: dict[str, Any]
    evidence_event_ids: tuple[str, ...] = ()
    relationship_ids: tuple[str, ...] = ()


def _rating_documents(world: EgoWorld, knowledge_graph: bool = False) -> list[MemoryDocument]:
    documents: list[MemoryDocument] = []
    for interaction in sorted(world.interactions, key=lambda item: item.event_id):
        person = world.pseudonyms[interaction.user_id]
        item = world.item_names.get(interaction.item_id, "Neutral Item")
        domain = interaction.domain_id
        if knowledge_graph:
            text = (
                f"({person}) -[rated:{interaction.rating:.2f}]-> ({item}); "
                f"({item}) -[in_domain]-> ({domain})."
            )
        else:
            text = f"{person} rated {item} in {domain} with score {interaction.rating:.2f}."
        documents.append(
            MemoryDocument(
                document_id=f"rating:{interaction.event_id}",
                text=text,
                kind="rating",
                payload={
                    "user_id": interaction.user_id,
                    "item_id": interaction.item_id,
                    "domain_id": domain,
                    "rating": interaction.rating,
                },
                evidence_event_ids=(interaction.event_id,),
            )
        )
    return documents


def _observed_documents(world: EgoWorld) -> list[MemoryDocument]:
    documents: list[MemoryDocument] = []
    for edge in sorted(world.relationships, key=lambda item: item.relationship_id):
        if edge.provenance != "observed":
            continue
        source = world.pseudonyms.get(edge.source_user_id, "Person")
        target = world.pseudonyms.get(edge.target_user_id, "Person")
        relation = edge.relation_type.replace("_", " ")
        documents.append(
            MemoryDocument(
                document_id=f"observed:{edge.relationship_id}",
                text=f"{source} has an observed {relation} relationship with {target}.",
                kind="observed_relationship",
                payload={
                    "source_user_id": edge.source_user_id,
                    "target_user_id": edge.target_user_id,
                    "relation_type": edge.relation_type,
                },
                relationship_ids=(edge.relationship_id,),
            )
        )
    return documents


def _derived_documents(
    world: EgoWorld, redact_derived_values: bool = False
) -> list[MemoryDocument]:
    documents: list[MemoryDocument] = []
    for edge in sorted(world.relationships, key=lambda item: item.relationship_id):
        if edge.provenance != "derived" or edge.domain_id is None or edge.weight is None:
            continue
        source = world.pseudonyms.get(edge.source_user_id, "Person")
        target = world.pseudonyms.get(edge.target_user_id, "Person")
        text = (
            f"{source} has a domain-conditioned behavioral-affinity relationship with "
            f"{target} in {edge.domain_id}."
            if redact_derived_values
            else (
                f"{source}'s {edge.domain_id} behavioral affinity with {target} is "
                f"{edge.weight:.4f}; support is {edge.support_count} shared items and "
                f"confidence is {edge.confidence:.4f}."
            )
        )
        documents.append(
            MemoryDocument(
                document_id=f"derived:{edge.relationship_id}",
                text=text,
                kind="derived_affinity",
                payload={
                    "source_user_id": edge.source_user_id,
                    "target_user_id": edge.target_user_id,
                    "domain_id": edge.domain_id,
                    "affinity": edge.weight,
                    "confidence": edge.confidence,
                    "support_count": edge.support_count,
                },
                evidence_event_ids=tuple(edge.evidence_ids),
                relationship_ids=(edge.relationship_id,),
            )
        )
    return documents


def _summary_documents(world: EgoWorld) -> list[MemoryDocument]:
    grouped: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for interaction in world.interactions:
        grouped[(interaction.user_id, interaction.domain_id)].append(interaction)
    documents: list[MemoryDocument] = []
    for (user_id, domain_id), interactions in sorted(grouped.items()):
        mean_rating = float(np.mean([item.rating for item in interactions]))
        person = world.pseudonyms[user_id]
        documents.append(
            MemoryDocument(
                document_id=f"summary:{user_id}:{domain_id}",
                text=(
                    f"{person}'s {domain_id} summary has {len(interactions)} ratings with "
                    f"an average score of {mean_rating:.2f}."
                ),
                kind="person_summary",
                payload={
                    "user_id": user_id,
                    "domain_id": domain_id,
                    "rating_count": len(interactions),
                    "mean_rating": mean_rating,
                },
                evidence_event_ids=tuple(
                    sorted(item.event_id for item in interactions)
                ),
            )
        )
    return documents


def build_memory(
    world: EgoWorld, architecture: str, redact_derived_values: bool = False
) -> list[MemoryDocument]:
    """Build one bounded memory representation without exposing raw IDs in text."""

    if architecture not in ARCHITECTURES:
        raise ValueError(f"Unsupported Phase II architecture: {architecture}")
    if architecture == "person_summary":
        documents = _summary_documents(world)
    elif architecture == "static_social_graph":
        documents = _observed_documents(world)
    elif architecture == "social_context_graph":
        documents = _observed_documents(world) + _derived_documents(
            world, redact_derived_values
        )
    elif architecture == "person_summary_plus_social_context_graph":
        documents = (
            _summary_documents(world)
            + _observed_documents(world)
            + _derived_documents(world, redact_derived_values)
        )
    elif architecture == "generic_knowledge_graph":
        documents = _rating_documents(world, knowledge_graph=True) + _observed_documents(world)
    else:
        documents = _rating_documents(world) + _observed_documents(world)
    return sorted(documents, key=lambda item: item.document_id)


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


class _Retriever:
    def __init__(self, documents: list[MemoryDocument], architecture: str, config: dict[str, Any]):
        self.documents = documents
        self.architecture = architecture
        self.config = config
        self.top_k = int(setting(config, "phase2", "retrieval_top_k", default=64))
        self._document_tokens = [_tokens(document.text) for document in documents]
        self._document_frequency = Counter(
            token for tokens in self._document_tokens for token in set(tokens)
        )
        self._average_length = (
            sum(len(tokens) for tokens in self._document_tokens) / len(documents)
            if documents
            else 0.0
        )
        self._vectorizer: TfidfVectorizer | None = None
        self._svd: TruncatedSVD | None = None
        self._dense_matrix: np.ndarray | None = None
        if architecture == "dense_rag" and documents:
            self._prepare_dense_index(config)

    def _prepare_dense_index(self, config: dict[str, Any]) -> None:
        self._vectorizer = TfidfVectorizer()
        sparse_matrix = self._vectorizer.fit_transform(
            [document.text for document in self.documents]
        )
        component_limit = min(
            int(setting(config, "phase2", "dense_components", default=32)),
            sparse_matrix.shape[0] - 1,
            sparse_matrix.shape[1] - 1,
        )
        if component_limit > 0:
            self._svd = TruncatedSVD(
                n_components=component_limit,
                random_state=int(setting(config, "seed", default=42)),
            )
            self._dense_matrix = self._svd.fit_transform(sparse_matrix)
        else:
            self._dense_matrix = sparse_matrix.toarray()

    def _rank(self, scores: np.ndarray, top_k: int) -> list[MemoryDocument]:
        order = sorted(
            range(len(self.documents)),
            key=lambda index: (-float(scores[index]), self.documents[index].document_id),
        )
        return [self.documents[index] for index in order[:top_k]]

    def _bm25(self, query: str) -> list[MemoryDocument]:
        query_terms = set(_tokens(query))
        document_count = len(self.documents)
        k1 = float(setting(self.config, "phase2", "bm25_k1", default=1.5))
        b = float(setting(self.config, "phase2", "bm25_b", default=0.75))
        scores: list[float] = []
        for tokens in self._document_tokens:
            counts = Counter(tokens)
            score = 0.0
            for term in query_terms:
                frequency = counts.get(term, 0)
                document_frequency = self._document_frequency.get(term, 0)
                if frequency == 0 or document_frequency == 0:
                    continue
                idf = math.log(
                    1.0
                    + (document_count - document_frequency + 0.5)
                    / (document_frequency + 0.5)
                )
                denominator = frequency + k1 * (
                    1.0 - b + b * len(tokens) / max(self._average_length, 1.0)
                )
                score += idf * frequency * (k1 + 1.0) / denominator
            scores.append(score)
        return self._rank(np.array(scores, dtype=float), min(self.top_k, document_count))

    def _dense(self, query: str) -> list[MemoryDocument]:
        if self._vectorizer is None or self._dense_matrix is None:
            return self.documents[: self.top_k]
        query_matrix = self._vectorizer.transform([query])
        query_vector = (
            self._svd.transform(query_matrix)[0]
            if self._svd is not None
            else query_matrix.toarray()[0]
        )
        norms = np.linalg.norm(self._dense_matrix, axis=1) * np.linalg.norm(query_vector)
        scores = np.divide(
            self._dense_matrix @ query_vector,
            norms,
            out=np.zeros(len(self.documents), dtype=float),
            where=norms != 0,
        )
        return self._rank(scores, min(self.top_k, len(self.documents)))

    def retrieve(self, query: str) -> list[MemoryDocument]:
        if self.architecture == "bm25":
            return self._bm25(query)
        if self.architecture == "dense_rag":
            return self._dense(query)
        return list(self.documents)


def _render_prompt(question: BenchmarkQuestion, documents: list[MemoryDocument]) -> str:
    memory = "\n".join(f"- {document.text}" for document in documents)
    choices = ", ".join(question.candidate_answers)
    return (
        "Use only the supplied memory. Return exactly one of the choices.\n\n"
        f"Memory:\n{memory}\n\nQuestion: {question.question}\nChoices: {choices}"
    )


def _rating_estimate(
    documents: list[MemoryDocument],
    focal_user_id: str,
    candidate_user_id: str,
    domain_id: str,
    config: dict[str, Any],
) -> dict[str, Any] | None:
    ratings: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    for document in documents:
        if document.kind != "rating":
            continue
        payload = document.payload
        ratings[(str(payload["user_id"]), str(payload["domain_id"]))][
            str(payload["item_id"])
        ] = float(payload["rating"])
    left = ratings.get((focal_user_id, domain_id), {})
    right = ratings.get((candidate_user_id, domain_id), {})
    common_items = sorted(set(left).intersection(right))
    if not common_items:
        return None
    left_values = np.array([left[item] for item in common_items], dtype=float)
    right_values = np.array([right[item] for item in common_items], dtype=float)
    correlation = pearson_similarity(left_values, right_values)
    shrinkage = float(setting(config, "affinity", "lambda", default=5.0))
    score = len(common_items) / (len(common_items) + shrinkage) * correlation
    return {
        "score": float(score),
        "support_count": len(common_items),
        "method": "shrunk_pearson",
    }


def _summary_estimate(
    documents: list[MemoryDocument],
    focal_user_id: str,
    candidate_user_id: str,
    domain_id: str,
    config: dict[str, Any],
) -> dict[str, Any] | None:
    summaries = {
        (str(document.payload["user_id"]), str(document.payload["domain_id"])): document.payload
        for document in documents
        if document.kind == "person_summary"
    }
    left = summaries.get((focal_user_id, domain_id))
    right = summaries.get((candidate_user_id, domain_id))
    if left is None or right is None:
        return None
    rating_scale = float(setting(config, "affinity", "rating_scale", default=4.0))
    score = 1.0 - abs(float(left["mean_rating"]) - float(right["mean_rating"])) / rating_scale
    return {
        "score": float(np.clip(score, -1.0, 1.0)),
        "support_count": min(int(left["rating_count"]), int(right["rating_count"])),
        "method": "mean_rating_summary",
        "support_semantics": "per_person_count_not_common_items",
    }


def _scg_estimate(
    documents: list[MemoryDocument],
    focal_user_id: str,
    candidate_user_id: str,
    domain_id: str,
) -> dict[str, Any] | None:
    source, target = canonical_pair(focal_user_id, candidate_user_id)
    matches = [
        document.payload
        for document in documents
        if document.kind == "derived_affinity"
        and canonical_pair(
            str(document.payload["source_user_id"]), str(document.payload["target_user_id"])
        )
        == (source, target)
        and str(document.payload["domain_id"]) == domain_id
    ]
    if not matches:
        return None
    best = max(
        matches,
        key=lambda payload: (float(payload["affinity"]), int(payload["support_count"])),
    )
    return {
        "score": float(best["affinity"]),
        "support_count": int(best["support_count"]),
        "method": "derived_affinity_edge",
    }


def _estimate(
    architecture: str,
    documents: list[MemoryDocument],
    world: EgoWorld,
    candidate_user_id: str,
    domain_id: str,
    config: dict[str, Any],
) -> dict[str, Any] | None:
    if architecture == "static_social_graph":
        return None
    if architecture == "person_summary":
        return _summary_estimate(
            documents, world.focal_user_id, candidate_user_id, domain_id, config
        )
    if architecture == "social_context_graph":
        return _scg_estimate(documents, world.focal_user_id, candidate_user_id, domain_id)
    if architecture == "person_summary_plus_social_context_graph":
        return _scg_estimate(documents, world.focal_user_id, candidate_user_id, domain_id) or (
            _summary_estimate(documents, world.focal_user_id, candidate_user_id, domain_id, config)
        )
    return _rating_estimate(documents, world.focal_user_id, candidate_user_id, domain_id, config)


def _mentioned_person(world: EgoWorld, question: BenchmarkQuestion) -> str:
    matches = []
    for person_id, name in world.pseudonyms.items():
        if person_id == world.focal_user_id:
            continue
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", question.question):
            matches.append((question.question.index(name), person_id))
    if not matches:
        raise AssertionError(f"abstention question names no candidate: {question.question_id}")
    return min(matches)[1]


def _predict(
    architecture: str,
    documents: list[MemoryDocument],
    world: EgoWorld,
    question: BenchmarkQuestion,
    config: dict[str, Any],
) -> tuple[str, dict[str, Any] | None]:
    minimum_support = int(setting(config, "benchmark", "min_common_items", default=3))
    if question.question_type == "abstention":
        candidate_id = _mentioned_person(world, question)
        estimate = _estimate(
            architecture, documents, world, candidate_id, question.target_domain, config
        )
        if estimate is None or int(estimate["support_count"]) < minimum_support:
            return INSUFFICIENT_EVIDENCE, estimate
        return ("HIGH" if float(estimate["score"]) >= 0 else "LOW"), estimate

    inverse = {name: person_id for person_id, name in world.pseudonyms.items()}
    candidates = [
        (choice, inverse[choice])
        for choice in question.candidate_answers
        if choice in inverse
    ]
    if len(candidates) != 2:
        raise AssertionError(f"expected two person choices: {question.question_id}")
    estimates = [
        (
            choice,
            _estimate(architecture, documents, world, person_id, question.target_domain, config),
        )
        for choice, person_id in candidates
    ]
    supported = [
        (choice, estimate)
        for choice, estimate in estimates
        if estimate is not None and int(estimate["support_count"]) >= minimum_support
    ]
    if len(supported) != len(candidates):
        return INSUFFICIENT_EVIDENCE, next(
            (estimate for _, estimate in estimates if estimate is not None), None
        )
    winner, estimate = max(
        supported,
        key=lambda pair: (float(pair[1]["score"]), int(pair[1]["support_count"]), pair[0]),
    )
    return winner, estimate


def _evidence_recall(question: BenchmarkQuestion, documents: list[MemoryDocument]) -> float:
    required = set(question.evidence_event_ids)
    if not required:
        return 1.0
    available = {
        event_id for document in documents for event_id in document.evidence_event_ids
    }
    return len(required.intersection(available)) / len(required)


def evaluate_phase2(
    worlds: list[EgoWorld],
    split_questions: dict[str, list[BenchmarkQuestion]],
    config: dict[str, Any],
    experiment_id: str = "phase2-local",
) -> list[ExperimentResult]:
    """Run every architecture on the same questions and candidate choices."""

    world_by_id = {world.world_id: world for world in worlds}
    questions_by_world: dict[str, list[tuple[str, BenchmarkQuestion]]] = defaultdict(list)
    for split, questions in sorted(split_questions.items()):
        for question in questions:
            if question.world_id not in world_by_id:
                raise AssertionError(f"missing world for {question.question_id}")
            questions_by_world[question.world_id].append((split, question))

    results: list[ExperimentResult] = []
    for architecture in ARCHITECTURES:
        for world_id in sorted(questions_by_world):
            world = world_by_id[world_id]
            documents = build_memory(world, architecture)
            retriever = _Retriever(documents, architecture, config)
            for split, question in questions_by_world[world_id]:
                query = f"{question.question} Choices: {' '.join(question.candidate_answers)}"
                started = perf_counter()
                retrieved = retriever.retrieve(query)
                predicted, estimate = _predict(architecture, retrieved, world, question, config)
                latency_ms = (perf_counter() - started) * 1000.0
                prompt = _render_prompt(question, retrieved)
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
                    "reasoner": "deterministic_scoring_v1",
                    "prompt_template": "phase2_v1",
                    "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                }
                if question.metadata.get("counterfactual_pair_id"):
                    metadata["counterfactual_pair_id"] = question.metadata[
                        "counterfactual_pair_id"
                    ]
                if estimate is not None:
                    metadata.update(
                        {
                            "estimated_score": float(estimate["score"]),
                            "estimated_support_count": int(estimate["support_count"]),
                            "estimate_method": estimate["method"],
                        }
                    )
                    if estimate.get("support_semantics"):
                        metadata["support_semantics"] = estimate["support_semantics"]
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


def _accuracy(results: list[ExperimentResult]) -> float:
    return sum(float(result.score or 0.0) for result in results) / len(results) if results else 0.0


def summarize_phase2(
    results: list[ExperimentResult], split_questions: dict[str, list[BenchmarkQuestion]]
) -> dict[str, Any]:
    """Summarize accuracy, abstention, retrieval, and counterfactual consistency."""

    question_by_id = {
        question.question_id: question
        for questions in split_questions.values()
        for question in questions
    }
    by_architecture: dict[str, list[ExperimentResult]] = defaultdict(list)
    for result in results:
        by_architecture[result.architecture].append(result)
    architecture_stats: dict[str, Any] = {}
    for architecture in ARCHITECTURES:
        architecture_results = by_architecture.get(architecture, [])
        by_split: dict[str, list[ExperimentResult]] = defaultdict(list)
        by_type: dict[str, list[ExperimentResult]] = defaultdict(list)
        pairs: dict[str, list[ExperimentResult]] = defaultdict(list)
        for result in architecture_results:
            question = question_by_id[result.question_id]
            by_split[str(result.metadata["split"])].append(result)
            by_type[question.question_type].append(result)
            pair_id = result.metadata.get("counterfactual_pair_id")
            if pair_id:
                pairs[str(pair_id)].append(result)
        abstention = by_type.get("abstention", [])
        non_abstention = [
            result
            for result in architecture_results
            if question_by_id[result.question_id].question_type != "abstention"
        ]
        architecture_stats[architecture] = {
            "question_count": len(architecture_results),
            "accuracy": _accuracy(architecture_results),
            "accuracy_by_split": {
                split: _accuracy(values) for split, values in sorted(by_split.items())
            },
            "accuracy_by_question_type": {
                question_type: _accuracy(values)
                for question_type, values in sorted(by_type.items())
            },
            "abstention_question_accuracy": _accuracy(abstention),
            "non_abstention_accuracy": _accuracy(non_abstention),
            "predicted_abstention_rate": (
                sum(result.answer == INSUFFICIENT_EVIDENCE for result in architecture_results)
                / len(architecture_results)
                if architecture_results
                else 0.0
            ),
            "mean_latency_ms": (
                sum(result.latency_ms or 0.0 for result in architecture_results)
                / len(architecture_results)
                if architecture_results
                else 0.0
            ),
            "mean_retrieved_documents": (
                sum(
                    int(result.metadata["retrieved_document_count"])
                    for result in architecture_results
                )
                / len(architecture_results)
                if architecture_results
                else 0.0
            ),
            "mean_evidence_recall": (
                sum(float(result.metadata["evidence_recall"]) for result in architecture_results)
                / len(architecture_results)
                if architecture_results
                else 0.0
            ),
            "counterfactual_pair_accuracy": (
                sum(_accuracy(values) == 1.0 for values in pairs.values()) / len(pairs)
                if pairs
                else None
            ),
            "answer_distribution": dict(
                sorted(Counter(result.answer for result in architecture_results).items())
            ),
        }
    return {
        "phase": "II",
        "reasoner": "deterministic_scoring_v1",
        "llm_status": "not_run",
        "llm_note": "This is an offline harness run; no downstream LLM is configured.",
        "question_count": len(question_by_id),
        "architectures": architecture_stats,
    }


def phase2_markdown(stats: dict[str, Any], run_id: str) -> str:
    lines = [
        "# Phase II controlled memory baselines",
        "",
        f"- Run: `{run_id}`",
        f"- Questions: {stats['question_count']}",
        f"- Reasoner: `{stats['reasoner']}`",
        "- LLM status: **not run**; this is a deterministic offline harness result.",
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
            "Dense RAG uses local TF-IDF followed by a deterministic LSA projection, "
            "not a pretrained embedding model.",
            "Static Social Graph intentionally has no rating or domain-affinity evidence "
            "and therefore abstains.",
            "Model-backed comparisons with the same downstream LLM remain the next "
            "unverified gate.",
            "",
        ]
    )
    return "\n".join(lines)
