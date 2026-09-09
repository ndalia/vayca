from scg.experiments.model_backed import ModelResponse
from scg.recommendation.llm import ResponseCache, parse_ranking


def test_parse_ranking_accepts_only_known_unique_candidates():
    assert parse_ranking('{"ranking":["i2","i1","i2","other"]}', ["i1", "i2"]) == [
        "i2",
        "i1",
    ]
    assert parse_ranking('{"ranking":["other"]}', ["i1", "i2"]) is None
    assert parse_ranking("not json", ["i1", "i2"]) is None


def test_response_cache_round_trip(tmp_path):
    cache = ResponseCache(tmp_path / "responses.sqlite")
    response = ModelResponse('{"ranking":["i1"]}', model="test", usage={"total_tokens": 3})
    cache.put("key", response)
    loaded = cache.get("key")
    cache.close()
    assert loaded == response
