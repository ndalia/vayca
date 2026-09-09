from scg.benchmark.generate import generate_questions
from scg.experiments.model_backed import (
    ARCHITECTURES,
    ModelResponse,
    OllamaChatClient,
    evaluate_phase2_llm,
    parse_model_answer,
    summarize_phase2_llm,
)


def test_model_answer_parser_requires_one_choice():
    choices = ["HIGH", "LOW", "INSUFFICIENT_EVIDENCE"]
    assert parse_model_answer('{"answer":"HIGH"}', choices) == "HIGH"
    assert parse_model_answer("The answer is LOW.", choices) == "LOW"
    assert parse_model_answer("HIGH or LOW", choices) is None


def test_ollama_client_parses_chat_response(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"model":"qwen3:8b","message":{"content":"{\\"answer\\":\\"HIGH\\"}"}}'

    def fake_urlopen(request, timeout):
        assert request.full_url == "http://127.0.0.1:11434/api/chat"
        assert timeout == 180.0
        return FakeResponse()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    response = OllamaChatClient().complete("memory")
    assert response.model == "qwen3:8b"
    assert response.text == '{"answer":"HIGH"}'


def test_model_backed_harness_uses_same_architectures(worlds, graph_data, config):
    _, _, _, affinities = graph_data
    questions = generate_questions(worlds, affinities, config)

    class FakeClient:
        model = "test-model"

        def complete(self, prompt: str) -> ModelResponse:
            assert "Choices:" in prompt
            return ModelResponse('{"answer":"INSUFFICIENT_EVIDENCE"}', model=self.model)

    split_questions = {"test": questions}
    results = evaluate_phase2_llm(
        worlds,
        split_questions,
        config,
        FakeClient(),
        "test-model-backed",
        question_limit_per_split=1,
    )
    assert len(results) == len(ARCHITECTURES)
    assert {result.metadata["reasoner"] for result in results} == {"openai_responses_v1"}
    stats = summarize_phase2_llm(results, split_questions, "test-model")
    assert stats["llm_status"] == "run"
    assert stats["llm_model"] == "test-model"
    assert stats["question_count"] == 1
