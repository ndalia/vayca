"""Common candidate generation and recommendation conditions."""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass
from math import log1p
from typing import Any

import numpy as np
from scipy.sparse import csr_matrix
from sklearn.decomposition import TruncatedSVD

from scg.config import setting
from scg.schema import CanonicalDataset, Interaction, Relationship

RECOMMENDATION_METHODS = (
    "popularity",
    "collaborative_filtering",
    "matrix_factorization",
    "history_only",
    "random_users",
    "direct_social_neighbors",
    "similarity_social_neighbors",
    "graph_context",
    "relationship_aware",
)
CANDIDATE_SAMPLINGS = ("popularity", "uniform")


@dataclass(frozen=True)
class UserSplit:
    user_id: str
    train: tuple[Interaction, ...]
    validation: Interaction | None
    test: Interaction


def _chronological(interactions: list[Interaction]) -> list[Interaction]:
    return sorted(
        interactions,
        key=lambda item: (
            item.timestamp is None,
            item.timestamp if item.timestamp is not None else 0,
            item.event_id,
        ),
    )


def temporal_user_splits(
    dataset: CanonicalDataset, min_interactions: int = 3
) -> dict[str, UserSplit]:
    """Hold out the latest two unique items per user without future leakage."""

    by_user: dict[str, list[Interaction]] = defaultdict(list)
    for interaction in dataset.interactions:
        by_user[interaction.user_id].append(interaction)
    splits: dict[str, UserSplit] = {}
    for user_id, values in sorted(by_user.items()):
        ordered = _chronological(values)
        unique_items: list[Interaction] = []
        seen_items: set[str] = set()
        for interaction in reversed(ordered):
            if interaction.item_id not in seen_items:
                unique_items.append(interaction)
                seen_items.add(interaction.item_id)
        unique_items.reverse()
        if len(ordered) < min_interactions or len(unique_items) < 2:
            continue
        test = unique_items[-1]
        validation = unique_items[-2] if len(unique_items) >= 3 else None
        holdout_ids = {test.item_id}
        if validation is not None:
            holdout_ids.add(validation.item_id)
        train = tuple(item for item in ordered if item.item_id not in holdout_ids)
        if not train:
            continue
        splits[user_id] = UserSplit(user_id, train, validation, test)
    return splits


def build_candidates(
    dataset: CanonicalDataset,
    split: UserSplit,
    candidate_count: int = 50,
    seed: int = 42,
    popularity_counts: dict[str, int] | None = None,
    negative_sampling: str = "popularity",
) -> list[str]:
    """Return one held-out positive plus deterministic negatives."""

    if candidate_count < 2:
        raise ValueError("candidate_count must be at least 2")
    if negative_sampling not in CANDIDATE_SAMPLINGS:
        raise ValueError(f"Unsupported negative sampling: {negative_sampling}")
    seen = {item.item_id for item in split.train}
    if split.validation is not None:
        seen.add(split.validation.item_id)
    target = split.test.item_id
    counts = (
        popularity_counts
        if popularity_counts is not None
        else {
            item_id: sum(interaction.item_id == item_id for interaction in split.train)
            for item_id in {interaction.item_id for interaction in split.train}
        }
    )
    negatives = [
        item.item_id
        for item in dataset.items
        if item.item_id not in seen and item.item_id != target
    ]
    if negative_sampling == "popularity":
        negatives.sort(key=lambda item_id: (-counts.get(item_id, 0), item_id))
    else:
        random.Random(f"{seed}:{split.user_id}:uniform-negatives").shuffle(negatives)
    result = [target, *negatives[: candidate_count - 1]]
    return result


class RecommendationEngine:
    """Run all recommendation conditions against the same user split."""

    def __init__(
        self,
        dataset: CanonicalDataset,
        splits: dict[str, UserSplit],
        config: dict[str, Any],
    ) -> None:
        self.dataset = dataset
        self.splits = splits
        self.config = config
        self.items = {item.item_id: item for item in dataset.items}
        self.ratings: dict[str, dict[str, float]] = {
            user_id: {item.item_id: item.rating for item in split.train}
            for user_id, split in splits.items()
        }
        self.users_by_item: dict[str, set[str]] = defaultdict(set)
        for user_id, values in self.ratings.items():
            for item_id in values:
                self.users_by_item[item_id].add(user_id)
        self.item_counts: dict[str, int] = defaultdict(int)
        self.item_totals: dict[str, float] = defaultdict(float)
        for values in self.ratings.values():
            for item_id, rating in values.items():
                self.item_counts[item_id] += 1
                self.item_totals[item_id] += rating
        self.neighbor_map = self._build_neighbor_map()
        self._mf: tuple[dict[str, int], dict[str, int], np.ndarray, np.ndarray] | None = None

    def _build_neighbor_map(self) -> dict[str, dict[str, list[Relationship]]]:
        neighbors: dict[str, dict[str, list[Relationship]]] = defaultdict(
            lambda: defaultdict(list)
        )
        for relationship in self.dataset.relationships:
            neighbors[relationship.source_user_id][relationship.target_user_id].append(
                relationship
            )
            if not relationship.directed:
                neighbors[relationship.target_user_id][relationship.source_user_id].append(
                    relationship
                )
        return neighbors

    def _user_similarity(self, left: str, right: str) -> float:
        first = self.ratings.get(left, {})
        second = self.ratings.get(right, {})
        common = sorted(set(first).intersection(second))
        if not common:
            return 0.0
        left_values = np.array([first[item] for item in common], dtype=float)
        right_values = np.array([second[item] for item in common], dtype=float)
        denominator = float(np.linalg.norm(left_values) * np.linalg.norm(right_values))
        return float(np.dot(left_values, right_values) / denominator) if denominator else 0.0

    def _item_similarity(self, left: str, right: str) -> float:
        first = self.items.get(left)
        second = self.items.get(right)
        if first is None or second is None:
            return 0.0
        first_values = set(first.categories or [first.domain_id])
        second_values = set(second.categories or [second.domain_id])
        category_score = len(first_values & second_values) / max(
            len(first_values | second_values), 1
        )
        first_text = set(self._item_text(first).lower().split())
        second_text = set(self._item_text(second).lower().split())
        text_score = len(first_text & second_text) / max(len(first_text | second_text), 1)
        return 0.7 * category_score + 0.3 * text_score

    @staticmethod
    def _item_text(item: Any) -> str:
        values = [*item.categories, item.domain_id, item.description or ""]
        values.extend(
            str(item.metadata[key])
            for key in ("name", "title", "city", "state", "genre")
            if item.metadata.get(key)
        )
        return " ".join(values)

    def _popularity_score(self, item_id: str) -> float:
        count = self.item_counts.get(item_id, 0)
        mean = self.item_totals[item_id] / count if count else 0.0
        return float(log1p(count) + 0.1 * mean)

    def _history_scores(self, user_id: str, candidates: list[str]) -> dict[str, float]:
        history = self.ratings.get(user_id, {})
        return {
            item_id: sum(
                rating * self._item_similarity(history_item, item_id)
                for history_item, rating in history.items()
            )
            for item_id in candidates
        }

    def _collaborative_scores(
        self, user_id: str, candidates: list[str], weights: dict[str, float] | None = None
    ) -> dict[str, float]:
        history = self.ratings.get(user_id, {})
        possible_users = {
            other
            for item_id in history
            for other in self.users_by_item.get(item_id, set())
            if other != user_id
        }
        similarities = {
            other: self._user_similarity(user_id, other)
            for other in possible_users
        }
        if weights is not None:
            similarities = {
                other: similarity * weights.get(other, 0.0)
                for other, similarity in similarities.items()
            }
        ranked_users = sorted(similarities, key=lambda other: (-similarities[other], other))[:100]
        return {
            item_id: self._weighted_item_score(
                item_id, [(other, similarities[other]) for other in ranked_users]
            )
            for item_id in candidates
        }

    def _weighted_item_score(
        self, item_id: str, weighted_users: list[tuple[str, float]]
    ) -> float:
        values = [
            (self.ratings[user_id][item_id], weight)
            for user_id, weight in weighted_users
            if item_id in self.ratings.get(user_id, {}) and weight > 0
        ]
        if not values:
            return 0.0
        return sum(rating * weight for rating, weight in values) / sum(
            weight for _, weight in values
        )

    def _direct_relationship_weights(self, user_id: str) -> dict[str, float]:
        max_neighbors = int(
            setting(self.config, "recommendation", "max_neighbors", default=10)
        )
        return {
            neighbor: 1.0
            for neighbor in sorted(self.neighbor_map.get(user_id, {}))[:max_neighbors]
        }

    def _graph_weights(self, user_id: str) -> dict[str, float]:
        direct = self._direct_relationship_weights(user_id)
        result = dict(direct)
        for neighbor in direct:
            for second in self.neighbor_map.get(neighbor, {}):
                if second != user_id and second not in result:
                    result[second] = 0.5
        return dict(
            sorted(result.items(), key=lambda item: (-item[1], item[0]))[
                : int(setting(self.config, "recommendation", "max_neighbors", default=10))
            ]
        )

    def _random_weights(self, user_id: str) -> dict[str, float]:
        target_count = len(self.neighbor_map.get(user_id, {}))
        all_users = sorted(user.user_id for user in self.dataset.users if user.user_id != user_id)
        target_count = min(
            target_count,
            int(setting(self.config, "recommendation", "max_neighbors", default=10)),
            len(all_users),
        )
        rng = random.Random(
            f"{setting(self.config, 'seed', default=42)}:random:{user_id}"
        )
        rng.shuffle(all_users)
        return {other: 1.0 for other in sorted(all_users[:target_count])}

    def _relationship_weights(self, user_id: str) -> dict[str, float]:
        type_weights = setting(
            self.config,
            "recommendation",
            "relationship_type_weights",
            default={},
        )
        result: dict[str, float] = {}
        for neighbor, relationships in self.neighbor_map.get(user_id, {}).items():
            best = 0.0
            for relationship in relationships:
                base = float(type_weights.get(relationship.relationship_type, 1.0))
                strength = (
                    max(float(relationship.relationship_strength), 0.0)
                    if relationship.relationship_strength is not None
                    else 1.0
                )
                best = max(best, base * strength)
            similarity = max(self._user_similarity(user_id, neighbor), 0.0)
            common_neighbors = len(
                set(self.neighbor_map.get(user_id, {}))
                & set(self.neighbor_map.get(neighbor, {}))
            )
            result[neighbor] = best * (0.5 + 0.5 * similarity) * (1.0 + 0.05 * common_neighbors)
        max_neighbors = int(
            setting(self.config, "recommendation", "max_neighbors", default=10)
        )
        return dict(
            sorted(result.items(), key=lambda item: (-item[1], item[0]))[:max_neighbors]
        )

    def _matrix_factorization(
        self,
    ) -> tuple[dict[str, int], dict[str, int], np.ndarray, np.ndarray]:
        if self._mf is not None:
            return self._mf
        users = sorted(self.ratings)
        items = sorted(self.items)
        user_index = {user_id: index for index, user_id in enumerate(users)}
        item_index = {item_id: index for index, item_id in enumerate(items)}
        rows: list[int] = []
        columns: list[int] = []
        values: list[float] = []
        for user_id, ratings in self.ratings.items():
            for item_id, rating in ratings.items():
                rows.append(user_index[user_id])
                columns.append(item_index[item_id])
                values.append(rating)
        matrix = csr_matrix((values, (rows, columns)), shape=(len(users), len(items)))
        component_limit = min(
            int(setting(self.config, "recommendation", "mf_components", default=16)),
            max(min(matrix.shape) - 1, 1),
        )
        if min(matrix.shape) < 2:
            user_factors = matrix.toarray()
            item_factors = np.ones((len(items), 1), dtype=float)
        else:
            svd = TruncatedSVD(
                n_components=component_limit,
                random_state=int(setting(self.config, "seed", default=42)),
            )
            user_factors = svd.fit_transform(matrix)
            item_factors = svd.components_.T
        self._mf = (user_index, item_index, user_factors, item_factors)
        return self._mf

    def score_candidates(
        self, user_id: str, candidates: list[str], method: str
    ) -> tuple[dict[str, float], dict[str, Any]]:
        if method not in RECOMMENDATION_METHODS:
            raise ValueError(f"Unsupported recommendation method: {method}")
        if method == "popularity":
            return (
                {item_id: self._popularity_score(item_id) for item_id in candidates},
                {"context_users": []},
            )
        if method == "history_only":
            return self._history_scores(user_id, candidates), {"context_users": [user_id]}
        if method == "collaborative_filtering":
            return self._collaborative_scores(user_id, candidates), {
                "context_users": "similar_users"
            }
        if method == "matrix_factorization":
            user_index, item_index, user_factors, item_factors = self._matrix_factorization()
            if user_id not in user_index:
                return {item_id: 0.0 for item_id in candidates}, {"context_users": []}
            user_vector = user_factors[user_index[user_id]]
            return {
                item_id: float(np.dot(user_vector, item_factors[item_index[item_id]]))
                if item_id in item_index
                else 0.0
                for item_id in candidates
            }, {"context_users": "latent_factors"}
        if method == "random_users":
            weights = self._random_weights(user_id)
        elif method == "direct_social_neighbors":
            weights = self._direct_relationship_weights(user_id)
        elif method == "similarity_social_neighbors":
            direct = self.neighbor_map.get(user_id, {})
            similarities = {
                neighbor: self._user_similarity(user_id, neighbor)
                for neighbor in direct
            }
            max_neighbors = int(
                setting(self.config, "recommendation", "max_neighbors", default=10)
            )
            weights = {
                neighbor: similarities[neighbor]
                for neighbor in sorted(
                    similarities,
                    key=lambda neighbor: (-similarities[neighbor], neighbor),
                )[:max_neighbors]
            }
        elif method == "graph_context":
            weights = self._graph_weights(user_id)
        else:
            weights = self._relationship_weights(user_id)
        scores = self._weighted_item_score_map(candidates, weights)
        return scores, {
            "context_users": sorted(weights),
            "context_user_count": len(weights),
            "relationship_weighting": method,
        }

    def _weighted_item_score_map(
        self, candidates: list[str], weights: dict[str, float]
    ) -> dict[str, float]:
        return {
            item_id: self._weighted_item_score(item_id, list(weights.items()))
            for item_id in candidates
        }
