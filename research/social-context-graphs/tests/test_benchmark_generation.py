from collections import Counter

from scg.benchmark.generate import generate_questions
from scg.benchmark.validate import validate_questions


def test_phase_one_generates_three_question_families_and_counterfactuals(
    worlds, graph_data, config
):
    ratings, _, _, affinities = graph_data
    questions = generate_questions(worlds, affinities, config)
    types = Counter(question.question_type for question in questions)
    assert types["domain_affinity"] > 0
    assert types["cross_domain"] > 0
    assert types["abstention"] > 0
    pairs = Counter(
        question.metadata.get("counterfactual_pair_id")
        for question in questions
        if question.metadata.get("counterfactual_pair_id")
    )
    assert pairs and all(count == 2 for count in pairs.values())
    assert all(len(question.candidate_answers) == 3 for question in questions)

    by_world = {
        world.world_id: [question for question in questions if question.world_id == world.world_id]
        for world in worlds
    }
    stats = validate_questions(
        {"train": sum(by_world.values(), [])}, worlds, ratings, affinities, config
    )
    assert stats["total_questions"] == len(questions)
