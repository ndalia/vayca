import pytest

from scg.benchmark.generate import generate_questions
from scg.benchmark.validate import assert_no_future_leakage


def test_generated_questions_have_no_future_evidence(worlds, graph_data, config):
    ratings, _, _, affinities = graph_data
    questions = generate_questions(worlds, affinities, config)
    assert_no_future_leakage(questions, worlds, ratings)

    question = questions[0].model_copy(update={"query_time": 0})
    with pytest.raises(AssertionError, match="future evidence"):
        assert_no_future_leakage([question], worlds, ratings)
