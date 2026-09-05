"""Provider-neutral DTOs returned by external-system protocols."""

from datetime import UTC, date, datetime

from pydantic import Field, field_validator

from .base import DomainModel, Metadata


class FlightObservation(DomainModel):
    flight_number: str = Field(min_length=1, max_length=20)
    provider_flight_id: str | None = Field(default=None, max_length=200)
    observed_at: datetime
    status: str = Field(min_length=1, max_length=100)
    origin_airport: str | None = Field(default=None, min_length=3, max_length=4)
    destination_airport: str | None = Field(default=None, min_length=3, max_length=4)
    departure_at: datetime | None = None
    arrival_at: datetime | None = None
    scheduled_departure_at: datetime | None = None
    estimated_departure_at: datetime | None = None
    actual_departure_at: datetime | None = None
    scheduled_arrival_at: datetime | None = None
    estimated_arrival_at: datetime | None = None
    actual_arrival_at: datetime | None = None
    delay_minutes: int | None = None
    departure_terminal: str | None = Field(default=None, max_length=50)
    departure_gate: str | None = Field(default=None, max_length=50)
    arrival_terminal: str | None = Field(default=None, max_length=50)
    arrival_gate: str | None = Field(default=None, max_length=50)
    marketing_airline_code: str | None = Field(default=None, max_length=3)
    operating_airline_code: str | None = Field(default=None, max_length=3)
    operating_flight_number: str | None = Field(default=None, max_length=20)
    origin_airport_icao: str | None = Field(default=None, max_length=4)
    destination_airport_icao: str | None = Field(default=None, max_length=4)
    origin_airport_name: str | None = Field(default=None, max_length=300)
    destination_airport_name: str | None = Field(default=None, max_length=300)
    origin_airport_city: str | None = Field(default=None, max_length=200)
    destination_airport_city: str | None = Field(default=None, max_length=200)
    departure_check_in_desk: str | None = Field(default=None, max_length=100)
    arrival_baggage_belt: str | None = Field(default=None, max_length=100)
    aircraft_model: str | None = Field(default=None, max_length=200)
    aircraft_registration: str | None = Field(default=None, max_length=50)
    last_updated: datetime | None = None
    provider: str | None = Field(default=None, max_length=100)
    fetched_at: datetime | None = None
    cancelled: bool = False
    diverted: bool = False
    source: str = Field(min_length=1, max_length=100)
    metadata: Metadata = Field(default_factory=dict)

    @field_validator(
        "observed_at",
        "departure_at",
        "arrival_at",
        "scheduled_departure_at",
        "estimated_departure_at",
        "actual_departure_at",
        "scheduled_arrival_at",
        "estimated_arrival_at",
        "actual_arrival_at",
        "last_updated",
        "fetched_at",
    )
    @classmethod
    def normalize_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamps must include a timezone")
        return value.astimezone(UTC)

    @field_validator("origin_airport", "destination_airport")
    @classmethod
    def normalize_airport(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None

    @field_validator(
        "marketing_airline_code",
        "operating_airline_code",
        "origin_airport_icao",
        "destination_airport_icao",
    )
    @classmethod
    def normalize_code(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None


class WeatherLocation(DomainModel):
    """Provider-neutral location metadata returned with a forecast."""

    name: str = Field(min_length=1, max_length=300)
    region: str | None = Field(default=None, max_length=200)
    country: str | None = Field(default=None, max_length=200)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: str | None = Field(default=None, max_length=100)


class WeatherCurrent(DomainModel):
    temperature_c: float | None = None
    temperature_f: float | None = None
    feels_like_c: float | None = None
    feels_like_f: float | None = None
    condition: str | None = Field(default=None, max_length=300)
    condition_code: int | None = None
    humidity_percent: int | None = Field(default=None, ge=0, le=100)
    wind_kph: float | None = Field(default=None, ge=0)
    wind_mph: float | None = Field(default=None, ge=0)
    precipitation_mm: float | None = Field(default=None, ge=0)
    uv_index: float | None = Field(default=None, ge=0)
    observed_at: datetime | None = None

    @field_validator("observed_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must include a timezone")
        return value.astimezone(UTC)


class WeatherDailyForecast(DomainModel):
    date: date
    high_c: float | None = None
    high_f: float | None = None
    low_c: float | None = None
    low_f: float | None = None
    condition: str | None = Field(default=None, max_length=300)
    rain_probability_percent: int | None = Field(default=None, ge=0, le=100)
    precipitation_mm: float | None = Field(default=None, ge=0)
    sunrise: str | None = Field(default=None, max_length=100)
    sunset: str | None = Field(default=None, max_length=100)


class WeatherHourlyForecast(DomainModel):
    timestamp: datetime
    temperature_c: float | None = None
    temperature_f: float | None = None
    condition: str | None = Field(default=None, max_length=300)
    condition_code: int | None = None
    rain_probability_percent: int | None = Field(default=None, ge=0, le=100)
    precipitation_mm: float | None = Field(default=None, ge=0)
    humidity_percent: int | None = Field(default=None, ge=0, le=100)
    wind_kph: float | None = Field(default=None, ge=0)

    @field_validator("timestamp")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return value.astimezone(UTC)


class WeatherForecast(DomainModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    forecast_at: datetime
    summary: str = Field(min_length=1, max_length=500)
    temperature_c: float | None = None
    precipitation_probability: float | None = Field(default=None, ge=0, le=1)
    source: str = Field(min_length=1, max_length=100)
    location: WeatherLocation | None = None
    current: WeatherCurrent | None = None
    daily_forecasts: list[WeatherDailyForecast] = Field(default_factory=list)
    hourly_forecasts: list[WeatherHourlyForecast] = Field(default_factory=list)
    provider: str | None = Field(default=None, max_length=100)
    fetched_at: datetime | None = None

    @field_validator("forecast_at", "fetched_at")
    @classmethod
    def normalize_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("weather timestamps must include a timezone")
        return value.astimezone(UTC)


# The existing flat observation is the canonical VAYCA flight-status contract.
FlightStatus = FlightObservation


class SearchResult(DomainModel):
    title: str = Field(min_length=1, max_length=500)
    url: str = Field(min_length=1, max_length=2_000)
    snippet: str = Field(default="", max_length=5_000)
    metadata: Metadata = Field(default_factory=dict)


class RouteEstimate(DomainModel):
    origin: str = Field(min_length=1, max_length=500)
    destination: str = Field(min_length=1, max_length=500)
    duration_minutes: int = Field(ge=0)
    distance_km: float | None = Field(default=None, ge=0)
    source: str = Field(min_length=1, max_length=100)


class StoredObject(DomainModel):
    key: str = Field(min_length=1, max_length=1_000)
    content_type: str = Field(min_length=1, max_length=200)
    size_bytes: int = Field(ge=0)


class ExecutionResult(DomainModel):
    accepted: bool
    status: str = Field(min_length=1, max_length=100)
    external_reference: str | None = Field(default=None, max_length=500)
    result: Metadata = Field(default_factory=dict)
