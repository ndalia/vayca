"""Production startup fails before resource creation and cannot select demo authority."""

import os
import subprocess
from pathlib import Path

import pytest

from vayca_agent.channels.registry import build_channel_registry
from vayca_agent.config import Settings, validate_runtime_settings
from vayca_agent.main import _default_container
from vayca_agent.providers.registry import build_provider_registry


def configured(tmp_path, **updates):
    return Settings(
        _env_file=None,
        **{
            "app_env": "production",
            "database_url": "postgresql+psycopg://dummy:dummy@localhost/vayca_runtime_test",
            "internal_api_key": "dummy-gateway",
            "internal_principal_secret": "dummy-principal",
            "flight_provider": "aerodatabox",
            "aerodatabox_api_key": "dummy-provider",
            "weather_provider": "open-meteo",
            "local_storage_path": str(tmp_path),
            "attachment_allowed_hosts": "media.example",
            **updates,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize(
    "updates,error",
    [
        ({"database_url": Settings.model_fields["database_url"].default}, "DATABASE_URL"),
        ({"database_url": "invalid-dsn-with-private-value"}, "DATABASE_URL"),
        ({"internal_api_key": None}, "INTERNAL_API_KEY"),
        ({"internal_api_key": "   "}, "INTERNAL_API_KEY"),
        ({"internal_principal_secret": None}, "INTERNAL_PRINCIPAL_SECRET"),
        ({"internal_principal_secret": "   "}, "INTERNAL_PRINCIPAL_SECRET"),
        ({"attachment_allowed_hosts": "   "}, "ATTACHMENT_ALLOWED_HOSTS"),
        ({"flight_provider": "fake"}, "Fake flight/weather"),
        ({"weather_provider": "fake"}, "Fake flight/weather"),
        ({"aerodatabox_api_key": None}, "AERODATABOX_API_KEY"),
        ({"weather_provider": "weatherapi", "weatherapi_api_key": None}, "WEATHERAPI_API_KEY"),
    ],
)
async def test_default_runtime_rejects_bad_config_before_opening_resources(
    tmp_path, monkeypatch, environment, updates, error
):
    def forbidden(*args, **kwargs):
        raise AssertionError("resource creation must not run")

    monkeypatch.setattr("vayca_agent.main.create_engine", forbidden)
    with pytest.raises(ValueError, match=error) as result:
        await _default_container(configured(tmp_path, app_env=environment, **updates))
    assert "invalid-dsn-with-private-value" not in str(result.value)
    assert "dummy-provider" not in str(result.value)


@pytest.mark.asyncio
async def test_real_registries_have_no_fake_or_simulated_fallbacks(tmp_path):
    settings = configured(tmp_path)
    validate_runtime_settings(settings, private_api=True)
    registry = build_provider_registry(settings)
    try:
        assert registry.flight.name == "aerodatabox"
        assert registry.weather.name == "open-meteo"
        assert not any("fake" in name or "simulated" in name for name in registry.names())
        for capability in ("executor", "maps", "search"):
            with pytest.raises(KeyError):
                registry.require(capability)
        assert build_channel_registry(settings).get("console") is None
    finally:
        await registry.flight.aclose()
        await registry.weather.aclose()


@pytest.mark.parametrize(
    "missing",
    [
        "whatsapp_access_token",
        "whatsapp_phone_number_id",
        "whatsapp_app_secret",
        "whatsapp_verify_token",
    ],
)
@pytest.mark.parametrize("value", [None, "   "])
def test_real_partial_whatsapp_configuration_is_an_error(tmp_path, missing, value):
    values = {
        "whatsapp_access_token": "dummy-access",
        "whatsapp_phone_number_id": "dummy-phone",
        "whatsapp_app_secret": "dummy-app",
        "whatsapp_verify_token": "dummy-verify",
    }
    values[missing] = value
    with pytest.raises(ValueError, match="All four WhatsApp credentials"):
        build_channel_registry(configured(tmp_path, **values))


@pytest.mark.parametrize("environment", ["development", "test"])
def test_local_demo_defaults_still_work(tmp_path, environment):
    settings = configured(
        tmp_path,
        app_env=environment,
        flight_provider="fake",
        weather_provider="fake",
        internal_api_key=None,
    )
    validate_runtime_settings(settings, private_api=True)
    registry = build_provider_registry(settings)
    assert registry.flight.name == registry.weather.name == "fake"
    assert registry.executor.name == "simulated"
    assert build_channel_registry(settings).get("console") is not None


def test_lab_only_runtime_allows_fake_external_providers(tmp_path):
    settings = configured(
        tmp_path,
        app_env="production",
        agent_lab_enabled=True,
        agent_lab_only=True,
        flight_provider="fake",
        weather_provider="fake",
    )
    validate_runtime_settings(settings, private_api=True, lab_only=True)
    registry = build_provider_registry(settings, lab_only=True)
    assert registry.flight.name == registry.weather.name == "fake"
    assert registry.executor.name == "simulated"


def test_lab_budget_and_worker_settings_accept_environment_aliases(monkeypatch):
    monkeypatch.setenv("AGENT_LAB_DAILY_MODEL_BUDGET_USD", "1.25")
    monkeypatch.setenv("AGENT_LAB_WORKER_PROJECT_ID", "project")
    monkeypatch.setenv("AGENT_LAB_WORKER_JOB_NAME", "worker")
    settings = Settings(_env_file=None)
    assert str(settings.agent_lab_daily_model_budget_usd) == "1.25"
    assert settings.agent_lab_worker_project_id == "project"
    assert settings.agent_lab_worker_job_name == "worker"


def test_worker_validation_does_not_require_private_api_authority(tmp_path):
    settings = configured(tmp_path, internal_api_key=None)
    validate_runtime_settings(settings, providers=True)
    validate_runtime_settings(settings)


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+asyncpg"])
def test_supported_database_url_aliases_remain_valid(tmp_path, scheme):
    validate_runtime_settings(
        configured(tmp_path, database_url=f"{scheme}://dummy:dummy@localhost/test"),
        private_api=True,
    )


@pytest.mark.parametrize("provider", [None, "fake"])
def test_deployment_refuses_implicit_demo_mode(provider):
    root = Path(__file__).resolve().parents[3]
    env = {"PATH": os.defpath, "PROJECT_ID": "dummy-project"}
    if provider:
        env["FLIGHT_PROVIDER"] = provider
    result = subprocess.run(
        ["sh", str(root / "infra/kubernetes/deploy.sh")], env=env, capture_output=True, timeout=5
    )
    assert result.returncode != 0
    assert b"FLIGHT_PROVIDER" in result.stderr or b"Fake flight/weather" in result.stderr
