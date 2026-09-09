"""Integrity checks that fail before any future LLM experiment runs."""

import re
from collections import Counter
from typing import Any

import pandas as pd

from scg.benchmark.generate import INSUFFICIENT_EVIDENCE
from scg.config import setting
from scg.graph.affinity import canonical_pair
from scg.schema import BenchmarkQuestion, EgoWorld
from scg.worlds.split import assert_no_split_leakage


def assert_no_future_leakage(
    questions: list[BenchmarkQuestion], worlds: list[EgoWorld], ratings: pd.DataFrame
) -> None:
    """Reject evidence events newer than the question's query time."""

    event_times = {
        str(row.event_id): (None if pd.isna(row.timestamp) else int(row.timestamp))
        for row in ratings.itertuples(index=False)
    }
    world_events = {
        world.world_id: {interaction.event_id for interaction in world.interactions}
        for world in worlds
    }
    for question in questions:
        if question.world_id not in world_events:
            raise AssertionError(f"question references unknown world: {question.world_id}")
        if not set(question.evidence_event_ids).issubset(world_events[question.world_id]):
            raise AssertionError(
                f"question references evidence outside its world: {question.question_id}"
            )
        if question.query_time is None:
            continue
        for event_id in question.evidence_event_ids:
            timestamp = event_times.get(event_id)
            if timestamp is not None and timestamp > question.query_time:
                raise AssertionError(f"future evidence in {question.question_id}: {event_id}")


def _affinity_index(affinities: pd.DataFrame) -> dict[tuple[str, str, str], Any]:
    return {
        (str(row.source_user_id), str(row.target_user_id), str(row.domain_id)): row
        for row in affinities.itertuples(index=False)
    }


def validate_questions(
    split_questions: dict[str, list[BenchmarkQuestion]],
    worlds: list[EgoWorld],
    ratings: pd.DataFrame,
    affinities: pd.DataFrame,
    config: dict[str, Any],
) -> dict[str, Any]:
    """Validate structural, semantic, split, and temporal benchmark invariants."""

    split_worlds = {
        name: [
            world
            for world in worlds
            if world.world_id in {question.world_id for question in questions}
        ]
        for name, questions in split_questions.items()
    }
    assert_no_split_leakage(split_worlds)
    world_by_id = {world.world_id: world for world in worlds}
    index = _affinity_index(affinities)
    minimum_support = int(setting(config, "benchmark", "min_common_items", default=3))
    minimum_gap = float(setting(config, "benchmark", "min_affinity_gap", default=0.30))
    seen_ids: set[str] = set()
    seen_questions: set[tuple[str, str]] = set()
    answer_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    domain_counts: Counter[str] = Counter()
    name_counts: Counter[str] = Counter()
    answer_positions: Counter[str] = Counter()
    all_questions: list[BenchmarkQuestion] = []

    for questions in split_questions.values():
        for question in questions:
            if question.question_id in seen_ids:
                raise AssertionError(f"duplicate question: {question.question_id}")
            seen_ids.add(question.question_id)
            duplicate_key = (question.world_id, question.question)
            if duplicate_key in seen_questions:
                raise AssertionError(f"duplicate question text in world: {question.question_id}")
            seen_questions.add(duplicate_key)
            if (
                len(question.candidate_answers) != 3
                or question.answer not in question.candidate_answers
            ):
                raise AssertionError(f"invalid answer choices: {question.question_id}")
            world = world_by_id.get(question.world_id)
            if world is None or question.target_domain not in {
                domain.domain_id for domain in world.domains
            }:
                raise AssertionError(f"invalid world/domain reference: {question.question_id}")
            visible_text = " ".join([question.question, *question.candidate_answers])
            if any(
                re.search(rf"\b{re.escape(person.person_id)}\b", visible_text)
                for person in world.people
            ):
                raise AssertionError(f"raw person identifier exposed: {question.question_id}")
            if question.answer == INSUFFICIENT_EVIDENCE:
                if int(question.metadata.get("support_count", minimum_support)) >= minimum_support:
                    raise AssertionError(
                        f"abstention has sufficient evidence: {question.question_id}"
                    )
            else:
                answer_person_id = str(question.metadata.get("answer_person_id", ""))
                comparison_id = str(question.metadata.get("comparison_person_id", ""))
                if world.pseudonyms.get(answer_person_id) != question.answer:
                    raise AssertionError(f"answer/name mismatch: {question.question_id}")
                answer_key = (
                    *canonical_pair(world.focal_user_id, answer_person_id),
                    question.target_domain,
                )
                comparison_key = (
                    *canonical_pair(world.focal_user_id, comparison_id),
                    question.target_domain,
                )
                answer_row = index.get(answer_key)
                comparison_row = index.get(comparison_key)
                if answer_row is None or comparison_row is None:
                    raise AssertionError(f"missing answer evidence: {question.question_id}")
                if int(answer_row.support_count) < minimum_support:
                    raise AssertionError(f"answer below support threshold: {question.question_id}")
                if float(answer_row.affinity) - float(comparison_row.affinity) < minimum_gap:
                    raise AssertionError(f"answer gap below threshold: {question.question_id}")
            for answer in question.candidate_answers:
                if answer != INSUFFICIENT_EVIDENCE:
                    name_counts[answer] += 1
            answer_counts[question.answer] += 1
            type_counts[question.question_type] += 1
            domain_counts[question.target_domain] += 1
            answer_positions[str(question.metadata.get("answer_position", -1))] += 1
            all_questions.append(question)

    assert_no_future_leakage(all_questions, worlds, ratings)
    total = len(all_questions)
    return {
        "total_questions": total,
        "by_split": {name: len(questions) for name, questions in split_questions.items()},
        "by_question_type": dict(sorted(type_counts.items())),
        "answer_distribution": dict(sorted(answer_counts.items())),
        "name_distribution": dict(sorted(name_counts.items())),
        "answer_position_distribution": dict(sorted(answer_positions.items())),
        "domain_distribution": dict(sorted(domain_counts.items())),
        "insufficient_evidence_ratio": answer_counts[INSUFFICIENT_EVIDENCE] / total
        if total
        else 0.0,
        "world_count": len({question.world_id for question in all_questions}),
        "split_names": sorted(split_questions),
    }
