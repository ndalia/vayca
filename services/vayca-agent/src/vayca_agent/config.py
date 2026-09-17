"""Environment-backed service settings."""

from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal
from uuid import UUID

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "test", "staging", "production"]
ModelRole = Literal["planner", "fast", "extractor", "research", "balanced", "reasoning"]
FlightProviderName = Literal["fake", "flightaware", "airlabs", "aerodatabox"]
WeatherProviderName = Literal["fake", "open-meteo", "weatherapi"]
SearchProviderName = Literal["fake"]
RecommendationProviderName = Literal["web", "google_places", "overture_google", "google_grounding"]


class Settings(BaseSettings):
    """Settings with safe local defaults and no required external credentials."""

    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = Field(
        default="vayca-agent",
        validation_alias=AliasChoices("APP_NAME", "VAYCA_AGENT_NAME"),
    )
    app_env: Environment = Field(
        default="development",
        validation_alias=AliasChoices("APP_ENV", "VAYCA_AGENT_ENV", "ENVIRONMENT"),
    )
    database_url: str = "postgresql+psycopg://vayca:vayca@localhost:54329/vayca"
    log_level: str = "INFO"
    internal_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("INTERNAL_API_KEY", "VAYCA_INTERNAL_API_KEY"),
    )
    internal_principal_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "INTERNAL_PRINCIPAL_SECRET", "VAYCA_INTERNAL_PRINCIPAL_SECRET"
        ),
        repr=False,
    )
    admin_username: str | None = Field(
        default=None,
        validation_alias=AliasChoices("ADMIN_USERNAME", "VAYCA_ADMIN_USERNAME"),
    )
    admin_password: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("ADMIN_PASSWORD", "VAYCA_ADMIN_PASSWORD"),
        repr=False,
    )
    agent_lab_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("AGENT_LAB_ENABLED", "VAYCA_AGENT_LAB_ENABLED"),
    )
    agent_lab_only: bool = Field(
        default=False,
        validation_alias=AliasChoices("AGENT_LAB_ONLY", "VAYCA_AGENT_LAB_ONLY"),
    )
    agent_lab_accounts_enabled: bool = False
    agent_lab_owner_email: str | None = None
    agent_lab_base_url: str | None = None
    agent_lab_allowed_models: str = "openai:gpt-4o-mini,openai:gpt-4.1-mini"
    agent_lab_daily_model_budget_usd: Decimal = Field(
        default=Decimal("1.00"),
        ge=0,
        le=1000,
        validation_alias=AliasChoices(
            "AGENT_LAB_DAILY_MODEL_BUDGET_USD", "VAYCA_AGENT_LAB_DAILY_MODEL_BUDGET_USD"
        ),
    )
    eval_judge_model: str = Field(
        default="openai:gpt-5.6-luna",
        validation_alias=AliasChoices("VAYCA_EVAL_JUDGE_MODEL", "EVAL_JUDGE_MODEL"),
    )
    eval_comparator_model: str = Field(
        default="openai:gpt-5.6-luna",
        validation_alias=AliasChoices("VAYCA_EVAL_COMPARATOR_MODEL", "EVAL_COMPARATOR_MODEL"),
    )
    eval_cloud_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("VAYCA_EVAL_CLOUD_ENABLED", "EVAL_CLOUD_ENABLED"),
    )
    eval_calibration_dataset_version: str = Field(
        default="operator-reviewed-v1",
        min_length=1,
        max_length=120,
        validation_alias="VAYCA_EVAL_CALIBRATION_DATASET_VERSION",
    )
    eval_daily_cloud_budget_usd: Decimal = Field(
        default=Decimal("1.00"),
        ge=0,
        le=1000,
        validation_alias=AliasChoices(
            "VAYCA_EVAL_DAILY_CLOUD_BUDGET_USD", "EVAL_DAILY_CLOUD_BUDGET_USD"
        ),
    )
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("VAYCA_OLLAMA_BASE_URL", "OLLAMA_BASE_URL"),
    )
    agent_lab_worker_project_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "AGENT_LAB_WORKER_PROJECT_ID", "VAYCA_AGENT_LAB_WORKER_PROJECT_ID"
        ),
    )
    agent_lab_worker_region: str = Field(
        default="us-west1",
        validation_alias=AliasChoices("AGENT_LAB_WORKER_REGION", "VAYCA_AGENT_LAB_WORKER_REGION"),
    )
    agent_lab_worker_job_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "AGENT_LAB_WORKER_JOB_NAME", "VAYCA_AGENT_LAB_WORKER_JOB_NAME"
        ),
    )
    loopmessage_webhook_token: SecretStr | None = Field(default=None)
    loopmessage_api_key: SecretStr | None = Field(default=None)
    loopmessage_sender_id: str | None = None
    whatsapp_access_token: SecretStr | None = None
    whatsapp_phone_number_id: str | None = None
    whatsapp_app_secret: SecretStr | None = None
    whatsapp_verify_token: SecretStr | None = None
    whatsapp_api_version: str = "v21.0"
    whatsapp_tenant_id: UUID | None = None
    whatsapp_user_id: UUID | None = None
    whatsapp_onboarding_flow_id: str | None = None
    whatsapp_preference_flow_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WHATSAPP_PREFERENCE_FLOW_ID", "VAYCA_WHATSAPP_PREFERENCE_FLOW_ID"
        ),
    )
    whatsapp_recommendation_flow_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WHATSAPP_RECOMMENDATION_FLOW_ID", "VAYCA_WHATSAPP_RECOMMENDATION_FLOW_ID"
        ),
    )
    itinerary_base_url: str | None = None
    recommendation_provider: RecommendationProviderName = Field(
        default="web",
        validation_alias=AliasChoices("RECOMMENDATION_PROVIDER", "VAYCA_RECOMMENDATION_PROVIDER"),
    )
    failure_issue_sync_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "FAILURE_ISSUE_SYNC_ENABLED", "VAYCA_FAILURE_ISSUE_SYNC_ENABLED"
        ),
    )
    failure_issue_sync_dry_run: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "FAILURE_ISSUE_SYNC_DRY_RUN", "VAYCA_FAILURE_ISSUE_SYNC_DRY_RUN"
        ),
    )
    failure_github_repository: str = Field(
        default="ndalia/vayca",
        validation_alias=AliasChoices(
            "FAILURE_GITHUB_REPOSITORY", "VAYCA_FAILURE_GITHUB_REPOSITORY"
        ),
    )
    failure_github_api_base_url: str = Field(
        default="https://api.github.com",
        validation_alias=AliasChoices(
            "FAILURE_GITHUB_API_BASE_URL", "VAYCA_FAILURE_GITHUB_API_BASE_URL"
        ),
    )
    failure_github_installation_token: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "FAILURE_GITHUB_INSTALLATION_TOKEN", "VAYCA_FAILURE_GITHUB_INSTALLATION_TOKEN"
        ),
    )
    failure_issue_sync_batch_size: int = Field(
        default=20,
        ge=1,
        le=100,
        validation_alias=AliasChoices(
            "FAILURE_ISSUE_SYNC_BATCH_SIZE", "VAYCA_FAILURE_ISSUE_SYNC_BATCH_SIZE"
        ),
    )
    recommendation_policy: str = Field(
        default="PROVEN_ONLY",
        validation_alias=AliasChoices("RECOMMENDATION_POLICY", "VAYCA_RECOMMENDATION_POLICY"),
    )
    google_places_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "GOOGLE_PLACES_API_KEY", "GOOGLE_MAPS_API_KEY", "GOOGLE_API_KEY"
        ),
    )
    google_maps_grounding_api_key: SecretStr | None = Field(default=None)
    places_corpus_manifest: str | None = None
    places_google_enrichment_enabled: bool = False
    places_max_external_calls: int = Field(default=2, ge=0, le=10)
    places_max_external_cost: float = Field(default=0.05, ge=0, le=10)
    places_daily_provider_calls: int = Field(
        default=20,
        ge=0,
        le=1_000,
        validation_alias=AliasChoices(
            "PLACES_DAILY_PROVIDER_CALLS", "VAYCA_PLACES_DAILY_PROVIDER_CALLS"
        ),
    )
    places_daily_provider_cost: float = Field(
        default=1.0,
        ge=0,
        le=1_000,
        validation_alias=AliasChoices(
            "PLACES_DAILY_PROVIDER_COST", "VAYCA_PLACES_DAILY_PROVIDER_COST"
        ),
    )
    places_candidate_limit: int = Field(default=100, ge=1, le=500)
    places_finalist_limit: int = Field(default=8, ge=1, le=20)
    grounding_verification_budget: int = Field(default=2, ge=0, le=2)
    # Public browser value shares the Places key; restrict that key to required APIs/origins.
    google_maps_embed_api_key: str | None = Field(default=None, repr=False)
    google_routes_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices("GOOGLE_ROUTES_ENABLED", "VAYCA_GOOGLE_ROUTES_ENABLED"),
    )
    overture_places_base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OVERTURE_PLACES_BASE_URL", "VAYCA_OVERTURE_PLACES_BASE_URL"),
    )
    recommendation_model: str = "gpt-4.1-mini"
    recommendation_cache_ttl_seconds: float = Field(
        default=300,
        ge=0,
        validation_alias=AliasChoices(
            "VAYCA_RECOMMENDATION_CACHE_TTL_SECONDS", "RECOMMENDATION_CACHE_TTL_SECONDS"
        ),
    )
    recommendation_cache_max_entries: int = Field(
        default=256,
        ge=1,
        validation_alias=AliasChoices(
            "VAYCA_RECOMMENDATION_CACHE_MAX_ENTRIES", "RECOMMENDATION_CACHE_MAX_ENTRIES"
        ),
    )
    recommendation_provider_call_budget: int = Field(
        default=12,
        ge=1,
        le=100,
        validation_alias=AliasChoices(
            "RECOMMENDATION_PROVIDER_CALL_BUDGET",
            "VAYCA_RECOMMENDATION_PROVIDER_CALL_BUDGET",
        ),
    )
    resend_webhook_secret: SecretStr | None = Field(default=None)
    resend_api_key: SecretStr | None = Field(default=None)
    resend_from_email: str | None = None
    openai_api_key: SecretStr | None = Field(default=None)
    openai_extraction_fallback: bool = Field(
        default=True,
        validation_alias="VAYCA_OPENAI_EXTRACTION_FALLBACK",
    )
    langsmith_api_key: SecretStr | None = Field(default=None)
    langsmith_tracing: bool = False
    langgraph_aes_key: SecretStr | None = None

    # Logical tiers are the stable application contract. Provider/model IDs are configuration.
    fast_model: str = Field(
        default="openai:gpt-4o-mini",
        validation_alias=AliasChoices("VAYCA_MODEL_FAST", "VAYCA_FAST_MODEL"),
    )
    balanced_model: str = Field(
        default="openai:gpt-4o-mini",
        validation_alias=AliasChoices("VAYCA_MODEL_BALANCED", "VAYCA_BALANCED_MODEL"),
    )
    reasoning_model: str = Field(
        default="openai:gpt-4o-mini",
        validation_alias=AliasChoices("VAYCA_MODEL_REASONING", "VAYCA_REASONING_MODEL"),
    )
    planner_model: str = Field(default="openai:gpt-4o-mini", validation_alias="VAYCA_PLANNER_MODEL")
    extractor_model: str = Field(
        default="openai:gpt-4o-mini", validation_alias="VAYCA_EXTRACTION_MODEL"
    )
    research_model: str = Field(
        default="openai:gpt-4o-mini", validation_alias="VAYCA_RESEARCH_MODEL"
    )

    flight_provider: FlightProviderName = "fake"
    flightaware_api_key: SecretStr | None = Field(default=None)
    airlabs_api_key: SecretStr | None = Field(default=None)
    aerodatabox_api_key: SecretStr | None = Field(default=None)
    aerodatabox_api_host: str = "aerodatabox.p.rapidapi.com"
    aerodatabox_api_base_url: str = "https://aerodatabox.p.rapidapi.com"
    weatherapi_api_key: SecretStr | None = Field(default=None)
    weather_provider: WeatherProviderName = "open-meteo"
    search_provider: SearchProviderName = "fake"
    storage_provider: Literal["local", "gcs"] = "local"
    gcs_bucket: str | None = None
    local_storage_path: str = "./var/storage"
    attachment_allowed_hosts: str = Field(
        default="",
        validation_alias=AliasChoices("ATTACHMENT_ALLOWED_HOSTS", "VAYCA_ATTACHMENT_ALLOWED_HOSTS"),
    )
    # Cloud Run keeps this process allocated CPU outside HTTP requests.
    embedded_inbox_worker: bool = False
    public_channel_only: bool = False
    request_max_in_flight: int = Field(
        default=20,
        ge=1,
        le=1000,
        validation_alias=AliasChoices("VAYCA_REQUEST_MAX_IN_FLIGHT", "REQUEST_MAX_IN_FLIGHT"),
    )
    checkpoint_auto_setup: bool = True

    host: str = "0.0.0.0"
    port: int = Field(default=8000, ge=1, le=65535)

    def model_for(self, role: ModelRole) -> str:
        """Return the provider-prefixed model configured for a graph role."""

        return getattr(self, f"{role}_model")

    def model_for_tier(self, tier: str) -> str:
        """Return the configured provider/model ID for a logical routing tier."""

        if tier not in {"fast", "balanced", "reasoning"}:
            raise ValueError(f"unknown model tier: {tier}")
        return getattr(self, f"{tier}_model")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process settings singleton."""

    return Settings()


def validate_runtime_settings(
    settings: Any,
    *,
    private_api: bool = False,
    providers: bool = False,
    lab_only: bool = False,
) -> None:
    """Reject implicit development authority before a real process opens resources."""
    if getattr(settings, "app_env", "development") in {"development", "test"}:
        return
    from sqlalchemy.engine import make_url

    value = getattr(settings, "database_url", None)
    if not value or value == Settings.model_fields["database_url"].default:
        raise ValueError("DATABASE_URL must be explicitly configured outside development/test")
    try:
        url = make_url(value)
        valid = url.get_backend_name() in {"postgres", "postgresql"} and bool(url.database)
    except Exception:
        valid = False
    if not valid:
        raise ValueError("DATABASE_URL must identify a PostgreSQL database")
    required = ["internal_api_key", "internal_principal_secret"] if private_api else []
    if private_api or providers:
        if private_api and not str(getattr(settings, "attachment_allowed_hosts", "") or "").strip():
            raise ValueError("ATTACHMENT_ALLOWED_HOSTS is required for private API runtimes")
        lab_only = lab_only and private_api and bool(getattr(settings, "agent_lab_enabled", False))
        flight = getattr(settings, "flight_provider", "fake")
        weather = getattr(settings, "weather_provider", "fake")
        if not lab_only and (flight == "fake" or weather == "fake"):
            raise ValueError("Fake flight/weather providers are forbidden outside development/test")
        if flight != "fake":
            required.append(f"{flight}_api_key")
        if weather == "weatherapi":
            required.append("weatherapi_api_key")
    for name in required:
        key = getattr(settings, name, None)
        key = key.get_secret_value() if isinstance(key, SecretStr) else key
        if not key or not str(key).strip():
            raise ValueError(f"{name.upper()} is required for the configured runtime")


class ModelFactory:
    """Create role-configured LangChain models without coupling graph logic."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def create(self, role: ModelRole, **model_options: Any) -> Any:
        """Initialize the configured model for one reasoning role."""

        from langchain.chat_models import init_chat_model

        configured = self.settings.model_for(role)
        provider, separator, model = configured.partition(":")
        if not separator:
            provider, model = "openai", configured
        if provider == "ollama":
            from vayca_agent.services.modeling import OllamaProvider

            timeout = float(model_options.pop("timeout", 20))
            model_options.pop("max_tokens", None)
            model_options.pop("max_retries", None)
            return OllamaProvider(
                model,
                base_url=self.settings.ollama_base_url,
                timeout=timeout,
            )
        kwargs: dict[str, Any] = {}
        if provider == "openai" and self.settings.openai_api_key:
            kwargs["api_key"] = self.settings.openai_api_key.get_secret_value()
        return init_chat_model(model, model_provider=provider, **kwargs, **model_options)


def init_chat_model_for_role(settings: Settings, role: ModelRole) -> Any:
    """Compatibility helper for callers that do not retain a factory."""

    return ModelFactory(settings).create(role)
