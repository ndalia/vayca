import pytest
from langgraph.checkpoint.memory import InMemorySaver

from vayca_agent.config import ModelFactory, Settings
from vayca_agent.providers.registry import build_provider_registry
from vayca_agent.services.runtime import create_runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("model_provider", ["none", "openai", "ollama"])
async def test_model_setup_preserves_attachment_storage(monkeypatch, tmp_path, model_provider):
    settings = Settings(
        _env_file=None,
        APP_ENV="test",
        OPENAI_API_KEY="test-not-a-real-key" if model_provider == "openai" else None,
        VAYCA_MODEL_FAST=f"{model_provider}:test",
        local_storage_path=str(tmp_path),
    )
    # Exercise real runtime assembly without making any model requests.
    monkeypatch.setattr(ModelFactory, "create", lambda self, role, **options: object())
    registry = build_provider_registry(settings)
    runtime = create_runtime(
        settings,
        session_factory=None,
        unit_of_work_factory=None,
        checkpointer=InMemorySaver(),
        provider_registry=registry,
    )
    try:
        assert runtime.provider_registry is registry
        assert runtime.attachment_service.storage is registry.storage
        assert (runtime.coordinator.model_router is not None) == (model_provider != "none")
    finally:
        await runtime.coordinator.aclose()
