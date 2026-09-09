"""Generate Phase I questions directly from structured graph evidence."""

import itertools
import json
import random
from collections import defaultdict
from typing import Any

import pandas as pd

from scg.config import setting
from scg.graph.affinity import canonical_pair
from scg.schema import BenchmarkQuestion, EgoWorld

INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"


def _index_affinities(affinities: pd.DataFrame) -> dict[tuple[str, str, str], dict[str, Any]]:
    return {
        (str(row.source_user_id), str(row.target_user_id), str(row.domain_id)): {
            "relationship_id": str(row.relationship_id),
            "affinity": float(row.affinity),
            "confidence": float(row.confidence),
            "support_count": int(row.support_count),
            "evidence_event_ids": json.loads(row.evidence_event_ids),
        }
        for row in affinities.itertuples(index=False)
    }


def _row(
    index: dict[tuple[str, str, str], dict[str, Any]], first: str, second: str, domain_id: str
) -> dict[str, Any] | None:
    source, target = canonical_pair(first, second)
    return index.get((source, target, domain_id))


def _shuffle_choices(choices: list[str], seed: int, key: str) -> list[str]:
    result = list(dict.fromkeys(choices))
    random.Random(f"{seed}:{key}").shuffle(result)
    return result


def _event_ids(*rows: dict[str, Any] | None) -> list[str]:
    return sorted({event_id for row in rows if row for event_id in row["evidence_event_ids"]})


def _question(
    world: EgoWorld,
    question_type: str,
    target_domain: str,
    text: str,
    choices: list[str],
    answer: str,
    evidence_event_ids: list[str],
    relationship_ids: list[str],
    metadata: dict[str, Any],
    seed: int,
    key: str,
) -> dict[str, Any]:
    metadata = dict(metadata)
    shuffled = _shuffle_choices(choices, seed, key)
    metadata["answer_position"] = shuffled.index(answer)
    return {
        "world_id": world.world_id,
        "question_type": question_type,
        "query_time": world.time_range[1],
        "question": text,
        "candidate_answers": shuffled,
        "answer": answer,
        "target_domain": target_domain,
        "evidence_event_ids": evidence_event_ids,
        "relationship_ids": relationship_ids,
        "metadata": metadata,
        "_key": key,
    }


def generate_questions(
    worlds: list[EgoWorld],
    affinities: pd.DataFrame,
    config: dict[str, Any],
) -> list[BenchmarkQuestion]:
    """Generate domain-affinity, cross-domain, and abstention questions."""

    index = _index_affinities(affinities)
    seed = int(setting(config, "seed", default=42))
    minimum_support = int(setting(config, "benchmark", "min_common_items", default=3))
    minimum_gap = float(setting(config, "benchmark", "min_affinity_gap", default=0.30))
    raw_questions: list[dict[str, Any]] = []
    abstention_candidates: list[dict[str, Any]] = []

    for world in sorted(worlds, key=lambda item: item.world_id):
        focal = world.focal_user_id
        focal_name = world.pseudonyms[focal]
        neighbors = list(world.metadata.get("one_hop_people", []))
        domain_candidates: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for domain_id in sorted(domain.domain_id for domain in world.domains):
            for person_id in sorted(neighbors):
                candidate = _row(index, focal, person_id, domain_id)
                if candidate and candidate["support_count"] >= minimum_support:
                    domain_candidates[domain_id][person_id] = candidate
                elif candidate is None or candidate["support_count"] < minimum_support:
                    abstention_candidates.append(
                        {
                            "world": world,
                            "domain_id": domain_id,
                            "person_id": person_id,
                            "other_rows": [
                                _row(index, focal, person_id, other_domain.domain_id)
                                for other_domain in world.domains
                                if other_domain.domain_id != domain_id
                            ],
                        }
                    )

            candidates = sorted(
                domain_candidates[domain_id].items(),
                key=lambda pair: (-pair[1]["affinity"], -pair[1]["confidence"], pair[0]),
            )
            if len(candidates) >= 2:
                winner_id, winner = candidates[0]
                runner_id, runner = min(
                    candidates[1:], key=lambda pair: (pair[1]["affinity"], pair[0])
                )
                if winner["affinity"] - runner["affinity"] >= minimum_gap:
                    winner_name, runner_name = (
                        world.pseudonyms[winner_id],
                        world.pseudonyms[runner_id],
                    )
                    key = f"domain:{world.world_id}:{domain_id}:{winner_id}:{runner_id}"
                    raw_questions.append(
                        _question(
                            world,
                            "domain_affinity",
                            domain_id,
                            (
                                "Whose historical behavior aligns more strongly with "
                                f"{focal_name}'s {domain_id} preferences?"
                            ),
                            [winner_name, runner_name, INSUFFICIENT_EVIDENCE],
                            winner_name,
                            _event_ids(winner, runner),
                            [winner["relationship_id"], runner["relationship_id"]],
                            {
                                "answer_person_id": winner_id,
                                "comparison_person_id": runner_id,
                                "affinity": winner["affinity"],
                                "comparison_affinity": runner["affinity"],
                                "support_count": winner["support_count"],
                                "minimum_common_items": minimum_support,
                                "difficulty": "medium",
                            },
                            seed,
                            key,
                        )
                    )

        # Reversed domain winners form a deterministic counterfactual pair.
        domain_ids = sorted(domain_candidates)
        paired = False
        for first_domain, second_domain in itertools.combinations(domain_ids, 2):
            first_people = set(domain_candidates[first_domain])
            second_people = set(domain_candidates[second_domain])
            for first_person, second_person in itertools.combinations(
                sorted(first_people & second_people), 2
            ):
                first_left = domain_candidates[first_domain][first_person]
                first_right = domain_candidates[first_domain][second_person]
                second_left = domain_candidates[second_domain][first_person]
                second_right = domain_candidates[second_domain][second_person]
                first_gap = abs(first_left["affinity"] - first_right["affinity"])
                second_gap = abs(second_left["affinity"] - second_right["affinity"])
                first_order = first_left["affinity"] - first_right["affinity"]
                second_order = second_left["affinity"] - second_right["affinity"]
                if (
                    first_gap < minimum_gap
                    or second_gap < minimum_gap
                    or first_order * second_order >= 0
                ):
                    continue
                pair_key = (
                    f"cross:{world.world_id}:{first_person}:{second_person}:"
                    f"{first_domain}:{second_domain}"
                )
                for domain_id, left, right in (
                    (first_domain, first_left, first_right),
                    (second_domain, second_left, second_right),
                ):
                    winner_id = (
                        first_person if left["affinity"] >= right["affinity"] else second_person
                    )
                    runner_id = second_person if winner_id == first_person else first_person
                    winner = left if winner_id == first_person else right
                    runner = right if winner_id == first_person else left
                    winner_name, runner_name = (
                        world.pseudonyms[winner_id],
                        world.pseudonyms[runner_id],
                    )
                    raw_questions.append(
                        _question(
                            world,
                            "cross_domain",
                            domain_id,
                            (
                                f"For a {domain_id} decision, whose historical behavior is more "
                                f"relevant to {focal_name}?"
                            ),
                            [winner_name, runner_name, INSUFFICIENT_EVIDENCE],
                            winner_name,
                            _event_ids(winner, runner),
                            [winner["relationship_id"], runner["relationship_id"]],
                            {
                                "answer_person_id": winner_id,
                                "comparison_person_id": runner_id,
                                "affinity": winner["affinity"],
                                "comparison_affinity": runner["affinity"],
                                "support_count": winner["support_count"],
                                "minimum_common_items": minimum_support,
                                "counterfactual_pair_id": pair_key,
                                "difficulty": "medium",
                            },
                            seed,
                            f"{pair_key}:{domain_id}",
                        )
                    )
                paired = True
                break
            if paired:
                break

    base_count = len(raw_questions)
    abstention_fraction = float(setting(config, "benchmark", "abstention_fraction", default=0.20))
    target_abstentions = int(
        round(base_count * abstention_fraction / max(1e-9, 1 - abstention_fraction))
    )
    abstention_count = 0
    for candidate in abstention_candidates:
        if abstention_count >= target_abstentions:
            break
        other_rows = [
            row
            for row in candidate["other_rows"]
            if row and row["support_count"] >= minimum_support
        ]
        if not other_rows:
            continue
        world = candidate["world"]
        domain_id = candidate["domain_id"]
        person_id = candidate["person_id"]
        person_name = world.pseudonyms[person_id]
        supporting = max(other_rows, key=lambda row: (row["support_count"], row["confidence"]))
        evidence_domain = next(
            other.domain_id
            for other in world.domains
            if _row(index, world.focal_user_id, person_id, other.domain_id) == supporting
        )
        key = f"abstention:{world.world_id}:{domain_id}:{person_id}"
        raw_questions.append(
            _question(
                world,
                "abstention",
                domain_id,
                (
                    f"How strongly do {world.pseudonyms[world.focal_user_id]}'s {domain_id} "
                    f"preferences align with {person_name}'s?"
                ),
                ["HIGH", "LOW", INSUFFICIENT_EVIDENCE],
                INSUFFICIENT_EVIDENCE,
                supporting["evidence_event_ids"],
                [supporting["relationship_id"]],
                {
                    "answer_person_id": person_id,
                    "support_count": 0,
                    "minimum_common_items": minimum_support,
                    "evidence_domain": evidence_domain,
                    "evidence_support_count": supporting["support_count"],
                    "difficulty": "hard",
                },
                seed,
                key,
            )
        )
        abstention_count += 1

    raw_questions.sort(key=lambda item: item["_key"])
    questions: list[BenchmarkQuestion] = []
    for index, raw in enumerate(raw_questions, start=1):
        raw.pop("_key")
        questions.append(
            BenchmarkQuestion(question_id=f"scg_{raw['question_type']}_{index:06d}", **raw)
        )
    return questions
