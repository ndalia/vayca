from scg.benchmark.generate import generate_questions
from scg.experiments.phase2 import ARCHITECTURES, build_memory, evaluate_phase2, summarize_phase2


def test_phase2_memory_text_keeps_raw_ids_out_of_model_context(worlds):
    for world in worlds:
        raw_ids = set(world.pseudonyms)
        for architecture in ARCHITECTURES:
            documents = build_memory(world, architecture)
            assert documents
            assert all(
                not any(raw_id in document.text for raw_id in raw_ids)
                for document in documents
            )


def test_phase2_label_blind_memory_hides_derived_values(worlds):
    documents = build_memory(worlds[0], "social_context_graph", redact_derived_values=True)
    derived = [document for document in documents if document.kind == "derived_affinity"]
    assert derived
    assert all("support is" not in document.text for document in derived)
    assert all("confidence is" not in document.text for document in derived)
    assert all("behavioral affinity" not in document.text for document in derived)


def test_phase2_composite_memory_combines_summary_and_social_context(worlds):
    documents = build_memory(
        worlds[0], "person_summary_plus_social_context_graph", redact_derived_values=True
    )
    assert {document.kind for document in documents} >= {
        "person_summary",
        "observed_relationship",
        "derived_affinity",
    }
    derived = [document for document in documents if document.kind == "derived_affinity"]
    assert all("support is" not in document.text for document in derived)


def test_phase2_offline_harness_runs_every_architecture(worlds, graph_data, config):
    _, _, _, affinities = graph_data
    questions = generate_questions(worlds, affinities, config)
    split_questions = {"test": questions}
    results = evaluate_phase2(worlds, split_questions, config, "test-phase2")
    assert len(results) == len(questions) * len(ARCHITECTURES)
    assert {result.architecture for result in results} == set(ARCHITECTURES)
    question_by_id = {question.question_id: question for question in questions}
    assert all(
        result.answer in question_by_id[result.question_id].candidate_answers
        for result in results
    )
    stats = summarize_phase2(results, split_questions)
    assert stats["question_count"] == len(questions)
    assert set(stats["architectures"]) == set(ARCHITECTURES)
