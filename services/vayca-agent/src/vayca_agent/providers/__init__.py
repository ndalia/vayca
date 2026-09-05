"""Provider protocols and local implementations."""

from .aerodatabox import AeroDataBoxError, AeroDataBoxFlightProvider, AeroDataBoxProvider
from .airlabs import AirLabsError, AirLabsFlightProvider
from .base import (
    ActionExecutor,
    FlightProvider,
    MapsProvider,
    SearchProvider,
    StorageProvider,
    WeatherLocationProvider,
    WeatherProvider,
)
from .errors import ProviderError
from .executor import SimulatedActionExecutor, SimulatedExecutor
from .fake import (
    FakeFlight,
    FakeFlightProvider,
    FakeMaps,
    FakeMapsProvider,
    FakeSearch,
    FakeSearchProvider,
    FakeWeather,
    FakeWeatherProvider,
)
from .flightaware import FlightAwareError, FlightAwareFlightProvider
from .openmeteo import OpenMeteoError, OpenMeteoWeatherProvider
from .registry import ProviderRegistry, ProviderResolver, build_provider_registry
from .storage import LocalFilesystemStorage, LocalStorageProvider
from .weatherapi import WeatherAPIError, WeatherAPIProvider, WeatherAPIWeatherProvider

__all__ = [
    "ActionExecutor",
    "AirLabsError",
    "AirLabsFlightProvider",
    "AeroDataBoxProvider",
    "AeroDataBoxFlightProvider",
    "AeroDataBoxError",
    "FakeFlight",
    "FakeFlightProvider",
    "FakeMaps",
    "FakeMapsProvider",
    "FakeSearch",
    "FakeSearchProvider",
    "FakeWeather",
    "FakeWeatherProvider",
    "FlightProvider",
    "FlightAwareError",
    "FlightAwareFlightProvider",
    "LocalFilesystemStorage",
    "LocalStorageProvider",
    "MapsProvider",
    "OpenMeteoError",
    "OpenMeteoWeatherProvider",
    "WeatherAPIProvider",
    "WeatherAPIWeatherProvider",
    "WeatherAPIError",
    "ProviderRegistry",
    "ProviderResolver",
    "SearchProvider",
    "SimulatedActionExecutor",
    "SimulatedExecutor",
    "StorageProvider",
    "WeatherProvider",
    "WeatherLocationProvider",
    "ProviderError",
    "build_provider_registry",
]
