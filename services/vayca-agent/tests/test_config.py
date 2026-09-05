from __future__ import annotations

from typing import Any

from vayca_agent.config import ModelFactory, Settings


def test_model_factory_uses_role_provider_without_a_paid_call(monkeypatch: Any) -> None:
    observed: dict[str, object] = {}

    def fake_init(model: str, **kwargs: object) -> object:
        observed.update(model=model, **kwargs)
        return observed

    monkeypatch.setattr("langchain.chat_models.init_chat_model", fake_init)
    settings = Settings(VAYCA_RESEARCH_MODEL="anthropic:claude-test")

    assert ModelFactory(settings).create("research") is observed
    assert observed == {"model": "claude-test", "model_provider": "anthropic"}
