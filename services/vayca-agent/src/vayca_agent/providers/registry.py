"""Provider-neutral registry and credential-free defaults."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from .aerodatabox import AeroDataBoxProvider
from .airlabs import AirLabsFlightProvider
from .base import (
    ActionExecutor,
    FlightProvider,
    MapsProvider,
    SearchProvider,
    StorageProvider,
    WeatherProvider,
)
from .executor import SimulatedActionExecutor
from .fake import FakeFlightProvider, FakeMapsProvider, FakeSearchProvider, FakeWeatherProvider
from .flightaware import FlightAwareFlightProvider
from .openmeteo import OpenMeteoWeatherProvider
from .storage import GoogleCloudStorage, LocalFilesystemStorage
from .weatherapi import WeatherAPIProvider

Provider = Any


class ProviderRegistry:
    """Resolve one configured provider implementation per domain seam."""

    def __init__(self, providers: Mapping[str, Provider] | None = None) -> None:
        self._providers: dict[str, Provider] = dict(providers or {})

    def register(
        self,
        kind: str,
        name: str | Provider,
        provider: Provider | None = None,
    ) -> None:
        if provider is None:
            provider = name
            name = getattr(provider, "name", "default")
        if not isinstance(name, str):
            raise TypeError("provider name must be a string")
        self._providers[f"{kind}:{name}"] = provider

    def get(self, kind: str, name: str = "default") -> Provider | None:
        provider = self._providers.get(f"{kind}:{name}")
        if provider is not None:
            return provider
        if name == "default":
            matches = [
                value for key, value in self._providers.items() if key.startswith(f"{kind}:")
            ]
            if len(matches) == 1:
                return matches[0]
        return None

    def require(self, kind: str, name: str = "default") -> Provider:
        provider = self.get(kind, name)
        if provider is None:
            raise KeyError(f"provider is not registered: {kind}:{name}")
        return provider

    def names(self) -> tuple[str, ...]:
        return tuple(self._providers)

    @property
    def flight(self) -> FlightProvider:
        return cast(FlightProvider, self.require("flight"))

    @property
    def weather(self) -> WeatherProvider:
        return cast(WeatherProvider, self.require("weather"))

    @property
    def search(self) -> SearchProvider:
        return cast(SearchProvider, self.require("search"))

    @property
    def maps(self) -> MapsProvider:
        return cast(MapsProvider, self.require("maps"))

    @property
    def storage(self) -> StorageProvider:
        return cast(StorageProvider, self.require("storage"))

    @property
    def executor(self) -> ActionExecutor:
        return cast(ActionExecutor, self.require("executor"))

    flight_provider = flight
    weather_provider = weather
    search_provider = search
    maps_provider = maps
    storage_provider = storage
    action_executor = executor


def build_flight_registry(
    settings: Any | None = None, *, lab_only: bool = False
) -> ProviderRegistry:
    """Shared flight construction for the API, monitor, and private lab."""
    local = getattr(settings, "app_env", "development") in {"development", "test"}
    configured_flight = getattr(settings, "flight_provider", "fake")
    allow_lab_fixtures = bool(
        lab_only
        and getattr(settings, "agent_lab_enabled", False)
        and getattr(settings, "agent_lab_only", False)
    )
    if not local and configured_flight == "fake" and not allow_lab_fixtures:
        raise ValueError("Fake flight providers are forbidden outside development/test")
    registry = ProviderRegistry()
    if local or allow_lab_fixtures:
        registry.register("flight", "fake", FakeFlightProvider())
    if configured_flight == "flightaware":
        api_key = getattr(settings, "flightaware_api_key", None)
        if not api_key:
            raise ValueError("FLIGHTAWARE_API_KEY is required for the flightaware provider")
        registry.register("flight", "flightaware", FlightAwareFlightProvider(api_key))
    if configured_flight == "airlabs":
        api_key = getattr(settings, "airlabs_api_key", None)
        if not api_key:
            raise ValueError("AIRLABS_API_KEY is required for the airlabs provider")
        registry.register("flight", "airlabs", AirLabsFlightProvider(api_key))
    if configured_flight == "aerodatabox":
        api_key = getattr(settings, "aerodatabox_api_key", None)
        if not api_key:
            raise ValueError("AERODATABOX_API_KEY is required for the aerodatabox provider")
        registry.register(
            "flight",
            "aerodatabox",
            AeroDataBoxProvider(
                api_key,
                api_host=getattr(settings, "aerodatabox_api_host", "aerodatabox.p.rapidapi.com"),
                base_url=getattr(
                    settings, "aerodatabox_api_base_url", "https://aerodatabox.p.rapidapi.com"
                ),
            ),
        )
    registry.register("flight", "default", registry.require("flight", configured_flight))
    return registry


def build_provider_registry(
    settings: Any | None = None,
    *,
    storage_root: str | None = None,
    lab_only: bool = False,
) -> ProviderRegistry:
    """Construct configured providers with explicit lab-only fixture support."""

    root = storage_root or getattr(settings, "local_storage_path", None) or "./var/storage"
    local = getattr(settings, "app_env", "development") in {"development", "test"}
    configured_weather = getattr(settings, "weather_provider", "fake")
    allow_lab_fixtures = bool(
        lab_only
        and getattr(settings, "agent_lab_enabled", False)
        and getattr(settings, "agent_lab_only", False)
    )
    if (
        not local
        and (getattr(settings, "flight_provider", "fake") == "fake" or configured_weather == "fake")
        and not allow_lab_fixtures
    ):
        raise ValueError("Fake flight/weather providers are forbidden outside development/test")
    registry = build_flight_registry(settings, lab_only=allow_lab_fixtures)
    if local or allow_lab_fixtures:
        registry.register("weather", "fake", FakeWeatherProvider())
    if getattr(settings, "weather_provider", "fake") == "open-meteo":
        registry.register("weather", "open-meteo", OpenMeteoWeatherProvider())
    if getattr(settings, "weather_provider", "fake") == "weatherapi":
        api_key = getattr(settings, "weatherapi_api_key", None)
        if not api_key:
            raise ValueError("WEATHERAPI_API_KEY is required for the weatherapi provider")
        registry.register("weather", "weatherapi", WeatherAPIProvider(api_key))
    registry.register("weather", "default", registry.require("weather", configured_weather))
    if local or allow_lab_fixtures:
        registry.register("search", "fake", FakeSearchProvider())
        registry.register("maps", "fake", FakeMapsProvider())
        registry.register("executor", "simulated", SimulatedActionExecutor())
    if getattr(settings, "storage_provider", "local") == "gcs":
        registry.register("storage", "gcs", GoogleCloudStorage(settings.gcs_bucket))
    else:
        registry.register("storage", "local", LocalFilesystemStorage(root))
    for kind, configured in (
        ("weather", getattr(settings, "weather_provider", "fake")),
        ("search", getattr(settings, "search_provider", "fake")),
        ("storage", getattr(settings, "storage_provider", "local")),
    ):
        if kind == "search" and not local:
            # Research uses its separate source-checked service in production.
            continue
        if registry.get(kind, configured) is None:
            raise ValueError(f"unsupported {kind} provider: {configured}")
    return registry


ProviderResolver = ProviderRegistry
