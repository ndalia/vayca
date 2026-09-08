"""Typed reservation extraction behind explicit model seams."""

from __future__ import annotations

import importlib
import inspect
import re
from base64 import b64encode
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator, model_validator

from vayca_agent.domain.base import DomainModel
from vayca_agent.domain.enums import TripItemKind
from vayca_agent.domain.messages import MessageAttachment

from .attachment_service import AttachmentEvidence, AttachmentService, MissingEvidenceError

_FLIGHT_NUMBER = re.compile(
    r"\b(?:flight\s*)?([A-Z][A-Z0-9]|[0-9][A-Z])[\s-]?(\d{1,4})\b",
    re.IGNORECASE,
)
_FLIGHT_STOPWORDS = {"OF", "ON", "IN", "TO", "AT", "NO", "IS", "AM", "PM", "UP", "OR"}
_ROUTE = re.compile(r"\b([A-Z]{3})\s*(?:→|->|to)\s*([A-Z]{3})\b", re.IGNORECASE)
_JOURNEY_ROUTE = re.compile(r"\b([A-Z]{3})\s*(?:[-–—]|→|->|to)\s*([A-Z]{3})\b", re.I)
_CLOCK = r"\d{1,2}:\d{2}\s*(?:a\.?m\.?|p\.?m\.?)"
_CARD_ROUTE = re.compile(
    rf"\b(?P<departure>[A-Z]{{3}})\s+(?P<departure_time>{_CLOCK})\s*"
    rf"(?:-|→|->|to)\s*(?P<arrival>[A-Z]{{3}})\s+(?P<arrival_time>{_CLOCK})\b",
    re.IGNORECASE,
)
_TIME_CARD_ROUTE = re.compile(
    rf"\b(?P<departure_time>{_CLOCK})\s+(?P<departure>[A-Z]{{3}})\b"
    rf"[\s\S]{{0,180}}?\b(?P<arrival_time>{_CLOCK})\s+(?P<arrival>[A-Z]{{3}})\b",
    re.IGNORECASE,
)
_BARE_TIME = re.compile(
    r"\b(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*"
    r"(?P<ampm>a\.?m\.?|p\.?m\.?)\b",
    re.IGNORECASE,
)
_DATE_WORDS = {
    "MON",
    "TUE",
    "WED",
    "THU",
    "FRI",
    "SAT",
    "SUN",
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
}
_VISIBLE_YEAR = re.compile(r"\b20\d{2}\b")
_COUNTDOWN_DAYS = re.compile(r"\b(\d{1,3})\s+days?\s+until\b", re.I)
_PAREN_AIRPORT = re.compile(r"\(([A-Z]{3})\)")
_CONFIRMATION = re.compile(
    r"\b(?:confirmation|record locator|booking reference|conf(?:irmation)?)"
    r"\s*(?:code|number|#|:)?\s*([A-Z0-9]{5,8})\b",
    re.IGNORECASE,
)
_PASSENGER = re.compile(
    r"\bpassenger(?:\s+name)?\s*[:#-]?\s*([A-Z][A-Z .'-]{2,80})"
    r"(?=\n|\||•|confirmation|$)",
    re.IGNORECASE,
)
_DATE_TIME = re.compile(
    r"\b(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?[,]?\s+(?P<year>20\d{2})"
    r"(?:\s*(?:at|[•|,-])?\s*)"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*"
    r"(?P<ampm>a\.?m\.?|p\.?m\.?)?\s*"
    r"(?P<tz>Z|UTC|GMT|PST|PDT|MST|MDT|CST|CDT|EST|EDT|[+-]\d{2}:?\d{2})?\b",
    re.IGNORECASE,
)
_DATE_WITHOUT_YEAR = re.compile(
    r"\b(?P<weekday>mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|"
    r"fri(?:day)?|sat(?:urday)?|sun(?:day)?)[, ]+"
    r"(?P<month>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?\b|"
    r"\b(?P<month_only>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|"
    r"nov(?:ember)?|dec(?:ember)?)\s+"
    r"(?P<day_only>\d{1,2})(?:st|nd|rd|th)?\b",
    re.IGNORECASE,
)
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_WEEKDAYS = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}
_TZ_OFFSETS = {
    "UTC": 0,
    "GMT": 0,
    "PST": -8,
    "PDT": -7,
    "MST": -7,
    "MDT": -6,
    "CST": -6,
    "CDT": -5,
    "EST": -5,
    "EDT": -4,
}


class ReservationExtractionModel(Protocol):
    async def extract_reservation(self, evidence: AttachmentEvidence) -> Mapping[str, Any]: ...


class ReservationEvidence(DomainModel):
    """A source span that justifies extracted reservation fields."""

    source: str = Field(min_length=1, max_length=2_000)
    excerpt: str = Field(default="", max_length=1_000)


class ReservationExtraction(DomainModel):
    """Nullable reservation fields; values are never asserted without evidence."""

    kind: TripItemKind | None = None
    title: str | None = Field(default=None, max_length=300)
    provider: str | None = Field(default=None, max_length=100)
    external_id: str | None = Field(default=None, max_length=200)
    confirmation_code: str | None = Field(default=None, max_length=200)
    departure_airport: str | None = Field(default=None, min_length=3, max_length=3)
    arrival_airport: str | None = Field(default=None, min_length=3, max_length=3)
    passenger_names: list[str] = Field(default_factory=list, max_length=20)
    departure_date: date | None = None
    departure_time_local: str | None = Field(default=None, max_length=32)
    arrival_time_local: str | None = Field(default=None, max_length=32)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    location: str | None = Field(default=None, max_length=500)
    evidence: list[ReservationEvidence] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0, le=1)
    extraction_method: Literal["local", "model"] | None = None

    @field_validator("starts_at", "ends_at")
    @classmethod
    def require_aware_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("reservation timestamps must include a timezone")
        return value.astimezone(UTC) if value is not None else None

    @field_validator("departure_airport", "arrival_airport")
    @classmethod
    def normalize_airport(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None

    @field_validator("passenger_names")
    @classmethod
    def normalize_passenger_names(cls, values: list[str]) -> list[str]:
        unique: dict[str, str] = {}
        for value in values:
            name = " ".join(value.split()).strip(" ,;|")
            if (
                name
                and any(char.isalpha() for char in name)
                and name.casefold() not in {"null", "none", "unknown", "n/a"}
                and not re.fullmatch(r"(?:show\s+)?passenger\s*\(?\d*\)?", name, re.I)
            ):
                unique.setdefault(name.casefold(), name)
        return list(unique.values())

    @model_validator(mode="after")
    def validate_window(self) -> ReservationExtraction:
        if self.starts_at and self.ends_at and self.ends_at < self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self

    @property
    def has_confirmed_fields(self) -> bool:
        return any(
            value is not None
            for value in (
                self.kind,
                self.title,
                self.provider,
                self.external_id,
                self.confirmation_code,
                self.departure_airport,
                self.arrival_airport,
                self.passenger_names or None,
                self.departure_date,
                self.departure_time_local,
                self.arrival_time_local,
                self.starts_at,
                self.ends_at,
                self.location,
            )
        )


class ReservationDocumentExtraction(DomainModel):
    """Every explicitly evidenced traveler and reservation in one attachment."""

    passenger_names: list[str] = Field(default_factory=list, max_length=50)
    reservations: list[ReservationExtraction] = Field(default_factory=list, max_length=20)
    journey_origin_airport: str | None = Field(default=None, min_length=3, max_length=3)
    journey_destination_airport: str | None = Field(default=None, min_length=3, max_length=3)
    journey_starts_on: date | None = None
    journey_ends_on: date | None = None

    @field_validator("journey_origin_airport", "journey_destination_airport")
    @classmethod
    def normalize_airport(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None

    @field_validator("passenger_names")
    @classmethod
    def normalize_passenger_names(cls, values: list[str]) -> list[str]:
        return ReservationExtraction.normalize_passenger_names(values)

    @model_validator(mode="after")
    def validate_window(self) -> ReservationDocumentExtraction:
        if self.journey_starts_on and self.journey_ends_on:
            if self.journey_ends_on < self.journey_starts_on:
                raise ValueError("journey_ends_on must be on or after journey_starts_on")
        return self


class ReservationExtractor:
    """Extract a typed reservation only from returned attachment evidence."""

    def __init__(
        self,
        attachment_service: AttachmentService,
        model: ReservationExtractionModel | Any | None = None,
        *,
        local_confidence_threshold: float = 0.8,
        router: Any | None = None,
    ) -> None:
        self.attachment_service = attachment_service
        self.model = model
        self.local_confidence_threshold = local_confidence_threshold
        self.router = router

    async def extract(
        self,
        attachment: MessageAttachment | Mapping[str, Any] | str,
        content: bytes | str | None = None,
        *,
        model_metadata: Mapping[str, Any] | None = None,
    ) -> ReservationExtraction:
        document = await self.extract_document(
            attachment, content, model_metadata=model_metadata
        )
        return document.reservations[0] if document.reservations else ReservationExtraction()

    async def extract_document(
        self,
        attachment: MessageAttachment | Mapping[str, Any] | str,
        content: bytes | str | None = None,
        *,
        reference_datetime: datetime | None = None,
        model_metadata: Mapping[str, Any] | None = None,
    ) -> ReservationDocumentExtraction:
        evidence = await self.attachment_service.extract(attachment, content)
        local = _extract_local_flight(evidence)
        inferred_date = _infer_visible_date(evidence.text, reference_datetime)
        if local.departure_date is None and inferred_date is not None:
            local = local.model_copy(update={"departure_date": inferred_date})
        journey_origin, journey_destination = _extract_journey_route(evidence.text)
        local_document = ReservationDocumentExtraction(
            passenger_names=local.passenger_names,
            reservations=[local] if local.has_confirmed_fields else [],
            journey_origin_airport=journey_origin,
            journey_destination_airport=journey_destination,
            journey_starts_on=local.departure_date,
        )
        local_is_complete = reference_datetime is None or (
            local.departure_date is not None and local.starts_at is not None
        )
        if (self.model is None and self.router is None) or (
            (local.confidence or 0) >= self.local_confidence_threshold and local_is_complete
        ):
            return local_document
        try:
            raw = await self._model_extract(
                evidence,
                reference_datetime=reference_datetime,
                model_metadata=model_metadata,
            )
        except Exception:
            if local.has_confirmed_fields:
                return local_document
            raise
        if isinstance(raw, ReservationDocumentExtraction):
            document = raw
        elif isinstance(raw, ReservationExtraction):
            document = ReservationDocumentExtraction(
                passenger_names=raw.passenger_names,
                reservations=[raw],
            )
        elif isinstance(raw, Mapping):
            document = (
                ReservationDocumentExtraction.model_validate(raw)
                if "reservations" in raw
                else ReservationDocumentExtraction(
                    passenger_names=list(raw.get("passenger_names") or []),
                    reservations=[ReservationExtraction.model_validate(raw)],
                )
            )
        else:
            raise MissingEvidenceError("reservation extractor returned no typed object")
        reservations: list[ReservationExtraction] = []
        for result in document.reservations:
            if len(document.reservations) == 1:
                # OCR is the strongest evidence for the literal flight code and clock values.
                # Keep the model for semantics, but do not let it rewrite a clearly visible time.
                result = _merge_local_flight(local, result)
            passenger_names = result.passenger_names
            if len(document.reservations) == 1 and not passenger_names:
                passenger_names = document.passenger_names
            update: dict[str, Any] = {
                "extraction_method": "model",
                "passenger_names": passenger_names,
            }
            if result.starts_at is not None and result.departure_time_local is None:
                update["departure_time_local"] = _local_clock_text(
                    result.starts_at, result.departure_airport
                )
            if result.ends_at is not None and result.arrival_time_local is None:
                update["arrival_time_local"] = _local_clock_text(
                    result.ends_at, result.arrival_airport
                )
            if result.departure_date is None and result.starts_at is not None:
                update["departure_date"] = local_airport_date(
                    result.starts_at, result.departure_airport
                )
            candidate_date = result.departure_date or (
                local_airport_date(result.starts_at, result.departure_airport)
                if result.starts_at is not None
                else None
            )
            if not _date_is_evidenced(
                evidence.text,
                candidate_date,
                reference_datetime=reference_datetime,
            ):
                update.update(departure_date=None, starts_at=None, ends_at=None)
            if result.has_confirmed_fields and not result.evidence:
                # Bind the model response to the exact attachment used. This adds
                # provenance, not inferred reservation content.
                update["evidence"] = [
                    ReservationEvidence(source=evidence.source, excerpt=evidence.text[:500])
                ]
            result = result.model_copy(update=update)
            if result.has_confirmed_fields and not result.evidence:
                raise MissingEvidenceError("reservation fields have no evidence reference")
            reservations.append(result)
        document_update: dict[str, Any] = {"reservations": reservations}
        if journey_origin and document.journey_origin_airport is None:
            document_update["journey_origin_airport"] = journey_origin
        if journey_destination and document.journey_destination_airport is None:
            document_update["journey_destination_airport"] = journey_destination
        if not _date_is_evidenced(
            evidence.text,
            document.journey_starts_on,
            reference_datetime=reference_datetime,
        ):
            document_update.update(journey_starts_on=None, journey_ends_on=None)
        elif (
            document.journey_starts_on is not None
            and document.journey_ends_on is not None
            and not _VISIBLE_YEAR.search(evidence.text)
            and document.journey_ends_on > document.journey_starts_on + timedelta(days=31)
        ):
            document_update["journey_ends_on"] = None
        if local.departure_date and _date_is_evidenced(
            evidence.text, local.departure_date, reference_datetime=reference_datetime
        ):
            document_update["journey_starts_on"] = local.departure_date
        return document.model_copy(update=document_update)

    extract_reservation = extract

    async def _model_extract(
        self,
        evidence: AttachmentEvidence,
        *,
        reference_datetime: datetime | None = None,
        model_metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        model = self.model
        if self.router is not None:
            from .modeling import ModelRequest, ModelTask

            reference = (
                f" The message was received at {reference_datetime.isoformat()}."
                if reference_datetime is not None
                else ""
            )
            instructions = (
                "Extract every visible flight segment and passenger. Separate the overall "
                "journey header from the individual flight card: put the overall route only in "
                "journey_origin_airport and journey_destination_airport, and take each segment's "
                "airports from the flight card beside its times. Do not invent a missing segment. "
                "On airline screenshots, the flight number is the code beside 'Operated by'; "
                "ignore page chrome such as '1 of 2' or '2 of 2'. Read the departure and arrival "
                "clock times directly from the flight card even when the calendar date is cropped; "
                "put those local clock values in departure_time_local and arrival_time_local. "
                "Use null for uncertain fields. A year may be inferred from the received time only "
                "when a visible relative countdown or a weekday/month/day combination makes it "
                "unambiguous; otherwise leave dates and timestamps null. Include timezone offsets "
                "and never fabricate people, confirmation details, or relationships."
                + reference
            )
            human: str | list[dict[str, Any]] = evidence.text
            if evidence.content_type.startswith("image/") and evidence.content:
                media_type = evidence.content_type.partition(";")[0]
                encoded = b64encode(evidence.content).decode("ascii")
                human = [
                    {
                        "type": "text",
                        "text": (
                            "OCR transcript (layout may be lossy):\n"
                            f"{evidence.text}"
                        ),
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{media_type};base64,{encoded}"},
                    },
                ]
            response = await self.router.generate_structured(
                ModelRequest(
                    messages=[("system", instructions), ("human", human)],
                    task_type=ModelTask.RESERVATION_EXTRACTION.value,
                    response_schema=ReservationDocumentExtraction,
                    latency_requirement_ms=30_000,
                    metadata={
                        **dict(model_metadata or {}),
                        "prompt_version": (model_metadata or {}).get(
                            "prompt_version", "prompt-v1"
                        ),
                        "policy_version": (model_metadata or {}).get(
                            "policy_version", "policy-v1"
                        ),
                        "reference_datetime": (
                            reference_datetime.isoformat() if reference_datetime else None
                        )
                    },
                ),
                verify=lambda result: isinstance(
                    result.structured_output, ReservationDocumentExtraction
                ),
            )
            return response.structured_output
        method = getattr(model, "extract_reservations", None)
        method = method or getattr(model, "extract_reservation", None)
        method = method or getattr(model, "extract", None)
        if method is None:
            structured = getattr(model, "with_structured_output", None)
            if structured is None:
                raise TypeError(
                    "configured reservation seam must expose extract_reservations or extract"
                )
            runner = structured(ReservationDocumentExtraction, method="json_schema")
            reference = (
                f" The message was received at {reference_datetime.isoformat()}."
                if reference_datetime is not None
                else ""
            )
            instructions = (
                "Extract every visible flight segment and passenger. Separate the overall "
                "journey header from the individual flight card: put the overall route only in "
                "journey_origin_airport and journey_destination_airport, and take each segment's "
                "airports from the flight card beside its times. Do not invent a missing segment. "
                "On airline screenshots, the flight number is the code beside 'Operated by'; "
                "ignore page chrome such as '1 of 2' or '2 of 2'. Read the departure and arrival "
                "clock times directly from the flight card even when the calendar date is cropped; "
                "put those local clock values in departure_time_local and arrival_time_local. "
                "Use null for uncertain fields. A year may be inferred from the received time only "
                "when a visible relative countdown or a weekday/month/day combination makes it "
                "unambiguous; otherwise leave dates and timestamps null. Include timezone offsets "
                "and never fabricate people, "
                f"confirmation details, or relationships.{reference}"
            )
            human: str | list[dict[str, Any]] = evidence.text
            if evidence.content_type.startswith("image/") and evidence.content:
                media_type = evidence.content_type.partition(";")[0]
                encoded = b64encode(evidence.content).decode("ascii")
                human = [
                    {
                        "type": "text",
                        "text": f"OCR transcript (layout may be lossy):\n{evidence.text}",
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{media_type};base64,{encoded}"},
                    },
                ]
            return await runner.ainvoke([("system", instructions), ("human", human)])
        try:
            value = method(evidence)
        except TypeError:
            value = method(evidence.text)
        if inspect.isawaitable(value):
            try:
                value = await value
            except TypeError:
                value = method(evidence.text)
                if inspect.isawaitable(value):
                    value = await value
        return value


def _extract_local_flight(evidence: AttachmentEvidence) -> ReservationExtraction:
    text = evidence.text
    flight_match = _select_flight_match(text)
    flight_number = (
        f"{flight_match.group(1).upper()}{flight_match.group(2)}" if flight_match else None
    )
    card = _card_details(text, flight_match)
    route_match = _ROUTE.search(text)
    departure: str | None
    arrival: str | None
    departure_clock: str | None
    arrival_clock: str | None
    if card is not None:
        departure, arrival, departure_clock, arrival_clock = card
    elif route_match:
        departure, arrival = (value.upper() for value in route_match.groups())
        departure_clock = arrival_clock = None
    else:
        airports = _PAREN_AIRPORT.findall(text)
        departure, arrival = (airports[0], airports[1]) if len(airports) >= 2 else (None, None)
        departure_clock = arrival_clock = None
    timestamp_matches = list(_DATE_TIME.finditer(text))
    timestamps = [
        _parse_timestamp(match, departure if index == 0 else arrival)
        for index, match in enumerate(timestamp_matches)
    ]
    clock_matches = list(_BARE_TIME.finditer(text))
    if departure_clock and arrival_clock:
        clock_values = [departure_clock, arrival_clock]
    elif timestamp_matches and len(timestamp_matches) >= len(clock_matches):
        clock_values = [
            _normalise_clock(f"{match.group('hour')}:{match.group('minute')} {match.group('ampm')}")
            if match.group("ampm")
            else f"{match.group('hour')}:{match.group('minute')}"
            for match in timestamp_matches[:2]
        ]
    elif clock_matches:
        clock_values = [_clock_text(match) for match in clock_matches[:2]]
    else:
        clock_values = []
    confirmation_match = _CONFIRMATION.search(text)
    passenger_names = [match.group(1).strip() for match in _PASSENGER.finditer(text)]
    score = sum(
        (
            0.25 if flight_number else 0,
            0.3 if departure and arrival else 0,
            0.3 if timestamps or clock_values else 0,
            0.1 if confirmation_match else 0,
            0.05 if passenger_names else 0,
        )
    )
    kind = TripItemKind.FLIGHT if flight_number or (departure and arrival) else None
    return ReservationExtraction(
        kind=kind,
        title=flight_number or (f"{departure} → {arrival}" if departure and arrival else None),
        external_id=flight_number,
        confirmation_code=(confirmation_match.group(1).upper() if confirmation_match else None),
        departure_airport=departure,
        arrival_airport=arrival,
        passenger_names=passenger_names,
        departure_date=(
            date(
                int(timestamp_matches[0].group("year")),
                _MONTHS[timestamp_matches[0].group("month")[:3].lower()],
                int(timestamp_matches[0].group("day")),
            )
            if timestamp_matches
            else None
        ),
        departure_time_local=clock_values[0] if clock_values else None,
        arrival_time_local=clock_values[1] if len(clock_values) > 1 else None,
        starts_at=timestamps[0] if timestamps else None,
        ends_at=timestamps[1] if len(timestamps) > 1 else None,
        evidence=(
            [ReservationEvidence(source=evidence.source, excerpt=text[:500])] if kind else []
        ),
        confidence=min(score, 0.99),
        extraction_method="local",
    )


def _select_flight_match(text: str) -> re.Match[str] | None:
    matches = [
        match
        for match in _FLIGHT_NUMBER.finditer(text)
        if match.group(1).upper() not in _FLIGHT_STOPWORDS
    ]
    if not matches:
        return None
    operated_by = [
        match
        for match in matches
        if re.search(r"\boperated\s+by\b", text[match.end() : match.end() + 80], re.IGNORECASE)
    ]
    return (operated_by or matches)[0]


def _card_details(
    text: str, flight_match: re.Match[str] | None
) -> tuple[str, str, str, str] | None:
    window = text[flight_match.end() :] if flight_match else text
    window = window[:400]
    direct = _TIME_CARD_ROUTE.search(window)
    if direct:
        return (
            direct.group("departure").upper(),
            direct.group("arrival").upper(),
            _normalise_clock(direct.group("departure_time")),
            _normalise_clock(direct.group("arrival_time")),
        )
    direct = _CARD_ROUTE.search(window)
    if direct:
        return (
            direct.group("departure").upper(),
            direct.group("arrival").upper(),
            _normalise_clock(direct.group("departure_time")),
            _normalise_clock(direct.group("arrival_time")),
        )

    times = list(_BARE_TIME.finditer(window))
    airports = [
        (match.group().upper(), match.start())
        for match in re.finditer(r"\b[A-Z]{3}\b", window)
        if match.group().upper() not in _DATE_WORDS
    ]
    candidates: list[tuple[int, int, str, str, str, str]] = []
    for index, (departure_time, arrival_time) in enumerate(zip(times, times[1:], strict=False)):
        following = [
            (code, position)
            for code, position in airports
            if arrival_time.end() <= position <= arrival_time.end() + 180
        ]
        if len(following) < 2:
            continue
        departure, arrival = following[0][0], following[1][0]
        candidates.append(
            (
                following[0][1] - arrival_time.end(),
                -index,
                departure,
                arrival,
                _clock_text(departure_time),
                _clock_text(arrival_time),
            )
        )
    if not candidates:
        return None
    _, _, departure, arrival, departure_clock, arrival_clock = min(candidates)
    return departure, arrival, departure_clock, arrival_clock


def _clock_text(match: re.Match[str]) -> str:
    return _normalise_clock(match.group(0))


def _normalise_clock(value: str) -> str:
    compact = re.sub(r"\s+", "", value).replace(".", "").upper()
    clock, ampm = compact[:-2], compact[-2:]
    hour, minute = clock.split(":", 1)
    return f"{int(hour)}:{minute} {ampm}"


def _local_clock_text(value: datetime, airport_code: str | None) -> str:
    local = local_airport_datetime(value, airport_code)
    return f"{local.strftime('%I:%M %p').lstrip('0')}"


def _merge_local_flight(
    local: ReservationExtraction, result: ReservationExtraction
) -> ReservationExtraction:
    updates: dict[str, Any] = {}
    for field_name in (
        "title",
        "external_id",
        "departure_airport",
        "arrival_airport",
        "departure_date",
        "departure_time_local",
        "arrival_time_local",
    ):
        value = getattr(local, field_name)
        if value is not None:
            updates[field_name] = value

    departure = local.departure_airport or result.departure_airport
    arrival = local.arrival_airport or result.arrival_airport
    starts_at = local.starts_at
    if starts_at is None and local.departure_date and local.departure_time_local:
        starts_at = _local_datetime_for_clock(
            local.departure_date, local.departure_time_local, departure
        )
    elif starts_at is None and result.starts_at and local.departure_time_local:
        starts_at = _replace_local_clock(result.starts_at, local.departure_time_local, departure)
    if starts_at is not None or local.departure_time_local:
        updates["starts_at"] = starts_at

    ends_at = local.ends_at
    if ends_at is None and result.ends_at and local.arrival_time_local:
        ends_at = _replace_local_clock(result.ends_at, local.arrival_time_local, arrival)
    if ends_at is None and local.departure_date and local.arrival_time_local:
        arrival_date = _arrival_date(
            local.departure_date,
            local.departure_time_local,
            local.arrival_time_local,
            result.ends_at,
            arrival,
        )
        ends_at = _local_datetime_for_clock(arrival_date, local.arrival_time_local, arrival)
    if ends_at is not None or local.arrival_time_local:
        updates["ends_at"] = ends_at
    return result.model_copy(update=updates)


def _local_datetime_for_clock(day: date, clock: str, airport_code: str | None) -> datetime | None:
    parsed = _clock_parts(clock)
    zone = _timezone(None, airport_code)
    if parsed is None or zone is None:
        return None
    hour, minute = parsed
    return _unique_local_instant(datetime(day.year, day.month, day.day, hour, minute), zone)


def _unique_local_instant(local: datetime, zone: timezone | ZoneInfo) -> datetime | None:
    """A wall clock must round-trip and identify exactly one instant, unless offset-explicit."""
    candidates = set()
    for fold in (0, 1):
        candidate = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if candidate.astimezone(zone).replace(tzinfo=None, fold=0) == local:
            candidates.add(candidate)
    return candidates.pop() if len(candidates) == 1 else None


def local_airport_datetime_for_clock(
    day: date, clock: str, airport_code: str | None
) -> datetime | None:
    """Build a UTC timestamp from a local airport clock and calendar date."""

    return _local_datetime_for_clock(day, clock, airport_code)


def _replace_local_clock(value: datetime, clock: str, airport_code: str | None) -> datetime | None:
    return _local_datetime_for_clock(local_airport_date(value, airport_code), clock, airport_code)


def _arrival_date(
    departure_date: date,
    departure_clock: str | None,
    arrival_clock: str,
    existing_end: datetime | None,
    arrival_airport: str | None,
) -> date:
    if existing_end is not None:
        return local_airport_date(existing_end, arrival_airport)
    departure_minutes = _clock_minutes(departure_clock)
    arrival_minutes = _clock_minutes(arrival_clock)
    if (
        departure_minutes is not None
        and arrival_minutes is not None
        and arrival_minutes <= departure_minutes
    ):
        return departure_date + timedelta(days=1)
    return departure_date


def _clock_minutes(value: str | None) -> int | None:
    parsed = _clock_parts(value) if value else None
    return parsed[0] * 60 + parsed[1] if parsed else None


def _clock_parts(value: str | None) -> tuple[int, int] | None:
    if not value:
        return None
    match = _BARE_TIME.fullmatch(value.strip())
    if match is None:
        clock_24 = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", value.strip())
        if clock_24:
            return int(clock_24[1]), int(clock_24[2])
        return None
    hour = int(match.group("hour"))
    minute = int(match.group("minute"))
    ampm = match.group("ampm").replace(".", "").upper()
    if not 1 <= hour <= 12 or minute > 59:
        return None
    if ampm == "PM" and hour < 12:
        hour += 12
    if ampm == "AM" and hour == 12:
        hour = 0
    return hour, minute


def _infer_visible_date(text: str, reference_datetime: datetime | None) -> date | None:
    if reference_datetime is None:
        return None
    countdown = _COUNTDOWN_DAYS.search(text)
    expected_days = int(countdown.group(1)) if countdown else None
    weekday_candidates: list[date] = []
    for match in _DATE_WITHOUT_YEAR.finditer(text):
        month_name = match.group("month") or match.group("month_only")
        day_text = match.group("day") or match.group("day_only")
        if month_name is None or day_text is None:
            continue
        month = _MONTHS[month_name[:3].lower()]
        day = int(day_text)
        for year in range(reference_datetime.year - 1, reference_datetime.year + 2):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            weekday = match.group("weekday")
            if weekday and candidate.weekday() != _WEEKDAYS[weekday[:3].lower()]:
                continue
            if (
                expected_days is not None
                and abs((candidate - reference_datetime.date()).days - expected_days) <= 2
            ):
                return candidate
            if weekday:
                weekday_candidates.append(candidate)
    return weekday_candidates[0] if len(weekday_candidates) == 1 else None


def _extract_journey_route(text: str) -> tuple[str | None, str | None]:
    match = _JOURNEY_ROUTE.search(text)
    return (match.group(1).upper(), match.group(2).upper()) if match else (None, None)


def _parse_timestamp(match: re.Match[str], airport_code: str | None) -> datetime | None:
    hour = int(match.group("hour"))
    ampm = (match.group("ampm") or "").replace(".", "").upper()
    if ampm == "PM" and hour < 12:
        hour += 12
    elif ampm == "AM" and hour == 12:
        hour = 0
    zone = _timezone(match.group("tz"), airport_code)
    if zone is None:
        return None
    value = datetime(
        int(match.group("year")),
        _MONTHS[match.group("month")[:3].lower()],
        int(match.group("day")),
        hour,
        int(match.group("minute")),
    )
    return _unique_local_instant(value, zone)


def _timezone(value: str | None, airport_code: str | None) -> timezone | ZoneInfo | None:
    if value:
        normalized = value.upper()
        if normalized == "Z":
            return UTC
        if normalized in _TZ_OFFSETS:
            return timezone(timedelta(hours=_TZ_OFFSETS[normalized]))
        sign = 1 if normalized[0] == "+" else -1
        digits = normalized[1:].replace(":", "")
        return timezone(sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:])))
    if not airport_code:
        return None
    airport = _airports().get(airport_code.upper())
    if not airport or not airport.get("tz"):
        return None
    try:
        return ZoneInfo(str(airport["tz"]))
    except ZoneInfoNotFoundError:
        return None


def local_airport_datetime(value: datetime, airport_code: str | None) -> datetime:
    zone = _timezone(None, airport_code)
    return value.astimezone(zone) if zone is not None else value


def local_airport_date(value: datetime, airport_code: str | None) -> date:
    return local_airport_datetime(value, airport_code).date()


def _date_is_evidenced(
    text: str,
    candidate: date | None,
    *,
    reference_datetime: datetime | None,
) -> bool:
    visible_years = {int(match.group()) for match in _VISIBLE_YEAR.finditer(text)}
    if candidate is None or reference_datetime is None or candidate.year in visible_years:
        return True
    for match in _DATE_WITHOUT_YEAR.finditer(text):
        month_name = match.group("month") or match.group("month_only")
        day_text = match.group("day") or match.group("day_only")
        weekday = match.group("weekday")
        if (
            month_name
            and day_text
            and weekday
            and candidate.month == _MONTHS[month_name[:3].lower()]
            and candidate.day == int(day_text)
            and candidate.weekday() == _WEEKDAYS[weekday[:3].lower()]
        ):
            return True
    countdown = _COUNTDOWN_DAYS.search(text)
    if countdown is None:
        return False
    expected_days = int(countdown.group(1))
    actual_days = (candidate - reference_datetime.date()).days
    return abs(actual_days - expected_days) <= 2


@lru_cache(maxsize=1)
def _airports() -> Mapping[str, Mapping[str, Any]]:
    return importlib.import_module("airportsdata").load("IATA")


__all__ = [
    "ReservationEvidence",
    "ReservationDocumentExtraction",
    "ReservationExtraction",
    "ReservationExtractionModel",
    "ReservationExtractor",
    "local_airport_date",
    "local_airport_datetime",
    "local_airport_datetime_for_clock",
]
