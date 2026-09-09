"""Versioned recommendation-pack loading and validation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator

from vayca_agent.domain.base import DomainModel

DEFAULT_PACK_ROOT = Path(__file__).resolve().parents[1] / "recommendation_packs"
DEFAULT_FILTERS = {
    "entity_type",
    "dietary_required",
    "price_max",
    "open_at",
    "itinerary_window",
}
DEFAULT_FEATURES = {
    "semantic_match",
    "quality",
    "price_fit",
    "distance_fit",
    "novelty",
    "weather_fit",
}
DEFAULT_RANKERS = {"weighted_v1"}


class PackFiles(DomainModel):
    intent: str
    taste: str | None = None
    questions: str | None = None
    filters: str
    features: str
    ranking: str
    reranking: str | None = None
    explanation: str | None = None
    policies: list[str] = Field(default_factory=list, max_length=30)


class PackPipeline(DomainModel):
    retrieval: list[str] = Field(default_factory=list, max_length=20)
    filters: list[str] = Field(default_factory=list, max_length=30)
    features: list[str] = Field(default_factory=list, max_length=50)
    ranker: str = Field(min_length=1, max_length=100)
    rerankers: list[str] = Field(default_factory=list, max_length=20)


class PackManifest(DomainModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    version: int = Field(ge=1)
    entity_type: str = Field(min_length=1, max_length=80)
    files: PackFiles
    pipeline: PackPipeline


class QuestionDefinition(DomainModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")
    text: str = Field(min_length=1, max_length=300)
    information_targets: list[str] = Field(min_length=1, max_length=10)
    ask_when: dict[str, float] = Field(default_factory=dict)

    @field_validator("ask_when")
    @classmethod
    def validate_thresholds(cls, value: dict[str, float]) -> dict[str, float]:
        if any(not 0 <= threshold <= 1 for threshold in value.values()):
            raise ValueError("question confidence thresholds must be between 0 and 1")
        return value


class FeatureFile(DomainModel):
    names: list[str] = Field(min_length=1, max_length=50)


class FilterFile(DomainModel):
    names: list[str] = Field(min_length=1, max_length=30)


class RankingFile(DomainModel):
    version: str = Field(min_length=1, max_length=100)
    weights: dict[str, float] = Field(min_length=1, max_length=50)

    @field_validator("weights")
    @classmethod
    def validate_weights(cls, value: dict[str, float]) -> dict[str, float]:
        if any(not 0 <= weight <= 1 for weight in value.values()):
            raise ValueError("ranking weights must be between 0 and 1")
        if not any(weight > 0 for weight in value.values()):
            raise ValueError("ranking requires at least one positive weight")
        return value


class RerankingFile(DomainModel):
    strategies: list[str] = Field(default_factory=list, max_length=20)


@dataclass(frozen=True, slots=True)
class LoadedRecommendationPack:
    manifest: PackManifest
    prompts: dict[str, str]
    questions: tuple[QuestionDefinition, ...]
    filters: tuple[str, ...]
    features: tuple[str, ...]
    ranking: RankingFile
    rerankers: tuple[str, ...]
    policies: dict[str, str]

    @property
    def id(self) -> str:
        return self.manifest.id

    @property
    def version(self) -> int:
        return self.manifest.version

    @property
    def ranking_strategy(self) -> str:
        return self.manifest.pipeline.ranker

    def prompt(self, name: str) -> str:
        try:
            return self.prompts[name]
        except KeyError as exc:
            raise KeyError(f"prompt is not configured for pack {self.id}: {name}") from exc


class RecommendationPackLoader:
    """Load immutable-on-disk pack definitions and fail closed on bad references."""

    def __init__(
        self,
        root: Path | str = DEFAULT_PACK_ROOT,
        *,
        known_filters: set[str] = DEFAULT_FILTERS,
        known_features: set[str] = DEFAULT_FEATURES,
        known_rankers: set[str] = DEFAULT_RANKERS,
    ) -> None:
        self.root = Path(root).resolve()
        self.known_filters = set(known_filters)
        self.known_features = set(known_features)
        self.known_rankers = set(known_rankers)

    def load(self, pack_id: str) -> LoadedRecommendationPack:
        pack_root = (self.root / pack_id).resolve()
        self._assert_inside_root(pack_root)
        manifest = PackManifest.model_validate(self._read_json(pack_root / "pack.json"))
        if manifest.id != pack_id:
            raise ValueError(f"pack directory {pack_id!r} does not match manifest {manifest.id!r}")
        if manifest.pipeline.ranker not in self.known_rankers:
            raise ValueError(f"unknown ranking strategy: {manifest.pipeline.ranker}")
        self._validate_names("filter", manifest.pipeline.filters, self.known_filters)
        self._validate_names("feature", manifest.pipeline.features, self.known_features)

        files = manifest.files
        prompts = {
            name: self._read_text(pack_root, path)
            for name, path in {
                "intent": files.intent,
                "taste": files.taste,
                "explanation": files.explanation,
            }.items()
            if path is not None
        }
        questions = self._read_questions(pack_root, files.questions)
        filters = FilterFile.model_validate(
            self._read_json(self._resolve(pack_root, files.filters))
        )
        features = FeatureFile.model_validate(
            self._read_json(self._resolve(pack_root, files.features))
        )
        ranking = RankingFile.model_validate(
            self._read_json(self._resolve(pack_root, files.ranking))
        )
        reranking = (
            RerankingFile.model_validate(
                self._read_json(self._resolve(pack_root, files.reranking))
            ).strategies
            if files.reranking
            else []
        )
        policies = {Path(path).stem: self._read_text(pack_root, path) for path in files.policies}
        if tuple(filters.names) != tuple(manifest.pipeline.filters):
            raise ValueError(f"filter file does not match pipeline for pack {pack_id}")
        if tuple(features.names) != tuple(manifest.pipeline.features):
            raise ValueError(f"feature file does not match pipeline for pack {pack_id}")
        if set(ranking.weights) - set(features.names):
            raise ValueError(f"ranking references an unconfigured feature for pack {pack_id}")
        if tuple(reranking) != tuple(manifest.pipeline.rerankers):
            raise ValueError(f"reranking file does not match pipeline for pack {pack_id}")
        return LoadedRecommendationPack(
            manifest=manifest,
            prompts=prompts,
            questions=tuple(questions),
            filters=tuple(filters.names),
            features=tuple(features.names),
            ranking=ranking,
            rerankers=tuple(reranking),
            policies=policies,
        )

    def validate_all(self) -> tuple[str, ...]:
        if not self.root.is_dir():
            raise ValueError(f"recommendation pack directory does not exist: {self.root}")
        pack_ids = tuple(sorted(path.name for path in self.root.iterdir() if path.is_dir()))
        for pack_id in pack_ids:
            self.load(pack_id)
        return pack_ids

    def _read_questions(self, pack_root: Path, path: str | None) -> tuple[QuestionDefinition, ...]:
        if path is None:
            return ()
        value = self._read_json(self._resolve(pack_root, path))
        rows = value.get("questions") if isinstance(value, dict) else value
        if not isinstance(rows, list):
            raise ValueError(f"questions file must contain a list: {path}")
        questions = tuple(QuestionDefinition.model_validate(row) for row in rows)
        if len({question.id for question in questions}) != len(questions):
            raise ValueError(f"question ids must be unique: {path}")
        return questions

    def _read_json(self, path: Path) -> Any:
        try:
            return json.loads(path.read_text())
        except FileNotFoundError as exc:
            raise ValueError(f"recommendation pack file is missing: {path}") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid recommendation pack JSON: {path}") from exc

    def _read_text(self, pack_root: Path, relative: str) -> str:
        path = self._resolve(pack_root, relative)
        try:
            text = path.read_text().strip()
        except FileNotFoundError as exc:
            raise ValueError(f"recommendation pack file is missing: {path}") from exc
        if not text:
            raise ValueError(f"recommendation pack file is empty: {path}")
        return text

    def _resolve(self, pack_root: Path, relative: str) -> Path:
        path = (pack_root / relative).resolve()
        self._assert_inside_root(path, root=pack_root)
        return path

    def _assert_inside_root(self, path: Path, *, root: Path | None = None) -> None:
        base = root or self.root
        if not path.is_relative_to(base):
            raise ValueError("recommendation pack file must stay inside its pack directory")

    @staticmethod
    def _validate_names(kind: str, names: list[str], known: set[str]) -> None:
        unknown = sorted(set(names) - known)
        if unknown:
            raise ValueError(f"unknown recommendation {kind}(s): {', '.join(unknown)}")


@lru_cache(maxsize=1)
def default_pack_loader() -> RecommendationPackLoader:
    return RecommendationPackLoader()


def validate_default_packs() -> tuple[str, ...]:
    return default_pack_loader().validate_all()


def next_question(
    pack: LoadedRecommendationPack, confidence: dict[str, float] | None = None
) -> QuestionDefinition | None:
    """Return the first configured question whose information is still uncertain."""

    confidence = confidence or {}
    for question in pack.questions:
        if all(
            confidence.get(target, 0.0) < threshold
            for target, threshold in question.ask_when.items()
        ):
            return question
    return pack.questions[0] if pack.questions else None
