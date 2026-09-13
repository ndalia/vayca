from __future__ import annotations

from typing import Any

import pytest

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


def test_model_tiers_are_configurable_independently() -> None:
    settings = Settings(
        VAYCA_MODEL_FAST="openai:fast",
        VAYCA_MODEL_BALANCED="openai:balanced",
        VAYCA_MODEL_REASONING="anthropic:reasoning",
    )

    assert settings.model_for_tier("fast") == "openai:fast"
    assert settings.model_for_tier("balanced") == "openai:balanced"
    assert settings.model_for_tier("reasoning") == "anthropic:reasoning"


@pytest.mark.asyncio
async def test_model_factory_builds_local_ollama_adapter_without_openai_credentials():
    settings = Settings(
        VAYCA_MODEL_FAST="ollama:llama3.2",
        VAYCA_OLLAMA_BASE_URL="http://ollama.test",
        OPENAI_API_KEY=None,
    )

    model = ModelFactory(settings).create("fast")

    assert model.name == "ollama"
    assert model.model == "llama3.2"
    assert model.base_url == "http://ollama.test"
    await model.aclose()


def test_google_api_key_alias_configures_places():
    settings = Settings(GOOGLE_API_KEY="google-key")

    assert settings.google_places_api_key.get_secret_value() == "google-key"


def test_places_daily_provider_budget_aliases_configure_limits():
    settings = Settings(
        PLACES_DAILY_PROVIDER_CALLS=7,
        PLACES_DAILY_PROVIDER_COST="0.35",
    )

    assert settings.places_daily_provider_calls == 7
    assert settings.places_daily_provider_cost == 0.35
