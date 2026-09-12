from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from vayca_agent.domain.actions import ProposedAction
from vayca_agent.domain.enums import ActionType, DependencyType, TripItemKind
from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.domain.trips import TripDependency, TripItem
from vayca_agent.providers.storage import LocalFilesystemStorage
from vayca_agent.services.attachment_service import (
    AttachmentService,
    MissingEvidenceError,
    UnsupportedAttachmentError,
)
from vayca_agent.services.coordinator import _infer_continuation_flight
from vayca_agent.services.impact_analysis import ImpactAnalysisService, ImpactStatus
from vayca_agent.services.local_extraction import AnyDocTextModel, RapidOCRTextModel
from vayca_agent.services.messaging import MessagingFormatter
from vayca_agent.services.policy_engine import PolicyEngine
from vayca_agent.services.reservation_extractor import (
    ReservationExtraction,
    ReservationExtractor,
    local_airport_datetime_for_clock,
)


def test_local_clock_accepts_24_hour_times_without_relaxing_invalid_times():
    day = date(2026, 9, 12)
    for clock, hour in (("00:00", 4), ("12:00 AM", 4), ("15:00", 19), ("3:00 PM", 19)):
        assert local_airport_datetime_for_clock(day, clock, "ATL") == datetime(
            2026, 9, 12, hour, tzinfo=UTC
        )
    for clock in ("24:00", "15:60", "00:00 AM", "13:00 PM", "15:00 garbage"):
        assert local_airport_datetime_for_clock(day, clock, "ATL") is None


@pytest.mark.asyncio
async def test_private_storage_failed_replace_preserves_previous_bytes(tmp_path, monkeypatch):
    from vayca_agent.providers import storage as module

    storage = LocalFilesystemStorage(tmp_path)
    await storage.put("owner/photo.jpg", b"original", content_type="image/jpeg")
    assert (tmp_path / "owner/photo.jpg").stat().st_mode & 0o777 == 0o600

    def fail(*args):
        raise OSError("simulated interrupted replacement")

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "replace", fail)
        with pytest.raises(OSError):
            await storage.put("owner/photo.jpg", b"replacement", content_type="image/jpeg")
    assert await storage.get("owner/photo.jpg") == b"original"
    assert [path.name for path in (tmp_path / "owner").iterdir()] == ["photo.jpg"]


def _item(tenant_id, trip_id, kind, title, starts_at, *, ends_at=None):
    return TripItem(
        tenant_id=tenant_id,
        trip_id=trip_id,
        kind=kind,
        title=title,
        starts_at=starts_at,
        ends_at=ends_at,
    )


def test_flight_delay_traverses_edges_and_leaves_unrelated_hotel_valid() -> None:
    tenant_id, trip_id = uuid4(), uuid4()
    flight = _item(
        tenant_id,
        trip_id,
        TripItemKind.FLIGHT,
        "UA218",
        datetime(2026, 9, 10, 15, tzinfo=UTC),
        ends_at=datetime(2026, 9, 10, 18, tzinfo=UTC),
    )
    rental = _item(
        tenant_id,
        trip_id,
        TripItemKind.RENTAL_CAR,
        "Rental pickup",
        datetime(2026, 9, 10, 18, 30, tzinfo=UTC),
    )
    dinner = _item(
        tenant_id,
        trip_id,
        TripItemKind.DINING,
        "Dinner",
        datetime(2026, 9, 10, 19, tzinfo=UTC),
    )
    hotel = _item(
        tenant_id,
        trip_id,
        TripItemKind.HOTEL,
        "Hotel",
        datetime(2026, 9, 10, 22, tzinfo=UTC),
    )
    edges = [
        TripDependency(
            tenant_id=tenant_id,
            trip_id=trip_id,
            source_item_id=flight.id,
            target_item_id=rental.id,
            relationship=DependencyType.AFTER,
            buffer_minutes=30,
        ),
        TripDependency(
            tenant_id=tenant_id,
            trip_id=trip_id,
            source_item_id=flight.id,
            target_item_id=dinner.id,
            relationship=DependencyType.AFTER,
            buffer_minutes=60,
        ),
    ]

    result = ImpactAnalysisService().analyze(flight, [flight, rental, dinner, hotel], edges, 180)

    assert result.for_item(dinner).status is ImpactStatus.IMPOSSIBLE
    assert result.for_item(rental).status is ImpactStatus.HIGH_RISK
    assert result.for_item(hotel).status is ImpactStatus.UNAFFECTED
    assert set(result.affected_item_ids) == {rental.id, dinner.id}


def test_policy_rules_hold_sensitive_actions_and_allow_only_explicit_restaurant_move() -> None:
    engine = PolicyEngine()
    action_kwargs = {
        "tenant_id": uuid4(),
        "trip_id": uuid4(),
        "title": "Move dinner",
        "description": "Move reservation",
        "idempotency_key": "action-1",
        "parameters": {"change_kind": "restaurant_move", "no_charge": True},
    }
    restaurant = ProposedAction(action_type=ActionType.UPDATE_TRIP_ITEM, **action_kwargs)
    paid = ProposedAction(
        action_type=ActionType.BOOK_RESERVATION,
        **{**action_kwargs, "idempotency_key": "action-2", "parameters": {"amount": 1}},
    )
    flight = ProposedAction(
        action_type=ActionType.RESCHEDULE_FLIGHT,
        **{**action_kwargs, "idempotency_key": "action-3", "parameters": {}},
    )
    cancel = ProposedAction(
        action_type=ActionType.CANCEL_RESERVATION,
        **{**action_kwargs, "idempotency_key": "action-4", "parameters": {}},
    )
    informational = ProposedAction(
        action_type=ActionType.SEND_MESSAGE,
        **{**action_kwargs, "idempotency_key": "action-5", "parameters": {"informational": True}},
    )

    assert engine.evaluate(restaurant).decision.requires_approval
    assert engine.evaluate(
        restaurant, policy={"allow_no_charge_restaurant_move": True}
    ).decision.allowed
    assert engine.evaluate(paid).decision.requires_approval
    assert engine.evaluate(flight).decision.requires_approval
    assert engine.evaluate(cancel).decision.requires_approval
    assert engine.evaluate(informational).decision.allowed


def test_date_less_connection_inherits_date_from_prior_arrival() -> None:
    previous = SimpleNamespace(
        kind=TripItemKind.FLIGHT,
        title="DL0681",
        external_id="DL0681",
        ends_at=datetime(2026, 9, 25, 11, 5, tzinfo=UTC),
        metadata_json={"departure_airport": "SFO", "arrival_airport": "ATL"},
    )
    extraction = ReservationExtraction(
        kind=TripItemKind.FLIGHT,
        external_id="DL1571",
        departure_airport="ATL",
        arrival_airport="STL",
        departure_time_local="8:20 AM",
        arrival_time_local="9:00 AM",
    )

    inferred, reason = _infer_continuation_flight(extraction, [previous])

    assert inferred.departure_date == date(2026, 9, 25)
    assert inferred.starts_at == datetime(2026, 9, 25, 12, 20, tzinfo=UTC)
    assert inferred.ends_at == datetime(2026, 9, 25, 14, tzinfo=UTC)
    assert reason == "after DL0681"


@pytest.mark.asyncio
async def test_attachment_service_fails_closed_without_pdf_or_vision_seams() -> None:
    service = AttachmentService()
    with pytest.raises(UnsupportedAttachmentError, match="PDF text extraction"):
        await service.extract(
            MessageAttachment(filename="ticket.pdf", content_type="application/pdf"), b"%PDF"
        )


@pytest.mark.asyncio
async def test_attachment_service_uses_vision_fallback_when_local_ocr_fails() -> None:
    class FailingVision:
        async def extract_text(self, *_args, **_kwargs):
            raise RuntimeError("local OCR unavailable")

    class FallbackVision:
        async def extract_text(self, content: bytes, **_kwargs):
            assert content == b"image-bytes"
            return "DL1571\nATL 8:20am\nSTL 9:00am"

    service = AttachmentService(
        vision_model=FailingVision(),
        vision_fallback_model=FallbackVision(),
    )
    evidence = await service.extract(
        MessageAttachment(filename="ticket.jpg", content_type="image/jpeg"), b"image-bytes"
    )

    assert evidence.extracted_by == "vision-fallback-model"
    assert "DL1571" in evidence.text


@pytest.mark.asyncio
async def test_attachment_service_captures_image_without_retaining_remote_url(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "vayca_agent.services.attachment_service.socket.getaddrinfo",
        lambda *args, **kwargs: [
            (2, 1, 6, "", ("93.184.216.34", 443)),
        ],
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url == "https://media.example/ticket.jpg"
        return httpx.Response(200, content=b"image-bytes", headers={"content-type": "image/jpeg"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        storage = LocalFilesystemStorage(tmp_path)
        service = AttachmentService(storage=storage, http_client=client)
        captured = await service.capture(
            MessageAttachment(
                filename="ticket.jpg",
                content_type="application/octet-stream",
                url="https://media.example/ticket.jpg",
            ),
            storage_key="tenant/message/ticket.jpg",
        )

    assert captured.url is None
    assert captured.content_type == "image/jpeg"
    assert await storage.get("tenant/message/ticket.jpg") == b"image-bytes"
    with pytest.raises(MissingEvidenceError, match="vision extraction"):
        await service.extract(
            MessageAttachment(filename="ticket.png", content_type="image/png"), b"not-an-image"
        )


@pytest.mark.asyncio
async def test_attachment_service_rejects_private_dns_destinations(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "vayca_agent.services.attachment_service.socket.getaddrinfo",
        lambda *args, **kwargs: [
            (2, 1, 6, "", ("127.0.0.1", 443)),
            (10, 1, 6, "", ("2001:db8::10", 443)),
        ],
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    service = AttachmentService(storage=LocalFilesystemStorage(tmp_path), http_client=client)
    try:
        with pytest.raises(UnsupportedAttachmentError, match="private address"):
            await service.capture(
                MessageAttachment(
                    filename="ticket.jpg",
                    content_type="image/jpeg",
                    url="https://media.example/ticket.jpg",
                ),
                storage_key="tenant/message/ticket.jpg",
                content=None,
            )
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_attachment_service_rejects_non_allowlisted_host(tmp_path) -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    service = AttachmentService(
        storage=LocalFilesystemStorage(tmp_path),
        http_client=client,
        allowed_download_hosts={"media.example"},
    )
    try:
        with pytest.raises(UnsupportedAttachmentError, match="not allowlisted"):
            await service.capture(
                MessageAttachment(
                    filename="ticket.jpg",
                    content_type="image/jpeg",
                    url="https://attacker.example/ticket.jpg",
                ),
                storage_key="tenant/message/ticket.jpg",
            )
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_reservation_extractor_binds_fake_output_to_source_evidence() -> None:
    class FakeModel:
        async def extract(self, text: str):
            assert "UA218" in text
            return {
                "title": "UA218",
                "confirmation_code": "ABC",
                "departure_airport": "sfo",
                "arrival_airport": "sea",
            }

    extractor = ReservationExtractor(AttachmentService(), FakeModel())
    result = await extractor.extract(
        MessageAttachment(filename="ticket.txt", content_type="text/plain"), "UA218 ABC"
    )
    assert result.title == "UA218"
    assert result.departure_airport == "SFO"
    assert result.arrival_airport == "SEA"
    assert result.evidence[0].source == "ticket.txt"


@pytest.mark.asyncio
async def test_local_flight_parser_avoids_model_fallback() -> None:
    class ModelMustNotRun:
        async def extract(self, text: str):
            raise AssertionError("high-confidence local extraction must not call a model")

    result = await ReservationExtractor(AttachmentService(), ModelMustNotRun()).extract(
        MessageAttachment(filename="ticket.txt", content_type="text/plain"),
        "Flight AS 1087\nSFO to SEA\nSeptember 3, 2026 at 6:00 PM\n"
        "Confirmation: TEST42\nPassenger: Test Traveler",
    )

    assert result.external_id == "AS1087"
    assert result.departure_airport == "SFO"
    assert result.arrival_airport == "SEA"
    assert result.starts_at == datetime(2026, 9, 4, 1, tzinfo=UTC)
    assert result.confirmation_code == "TEST42"
    assert result.confidence == pytest.approx(0.99)
    assert result.extraction_method == "local"


@pytest.mark.asyncio
async def test_local_flight_parser_ignores_page_count_and_reads_card_times() -> None:
    class ModelMustNotRun:
        async def extract(self, text: str):
            raise AssertionError("the card is readable without a model")

    result = await ReservationExtractor(AttachmentService(), ModelMustNotRun()).extract(
        MessageAttachment(filename="flight-card.txt", content_type="text/plain"),
        "SFO - STL\n1:39 BACK\n2 of 2\nDL1571 Operated by Delta Air Lines\n"
        "8:20am 9:00am ATL 1h 40m STL",
    )

    assert result.external_id == "DL1571"
    assert result.departure_airport == "ATL"
    assert result.arrival_airport == "STL"
    assert result.departure_time_local == "8:20 AM"
    assert result.arrival_time_local == "9:00 AM"


@pytest.mark.asyncio
async def test_local_card_layout_keeps_segment_times_and_visible_weekday_date() -> None:
    document = await ReservationExtractor(AttachmentService()).extract_document(
        MessageAttachment(filename="flight.txt", content_type="text/plain"),
        """What's Next
Mon, Sep 28 | 6:55pm - 11:59pm
24 Days Until Check In
DL1492 Operated by Delta Air Lines
6:55pm STL
3h 15m
St. Louis, MO, US
9:10pm SLC
Salt Lake City, UT, US""",
        reference_datetime=datetime(2026, 9, 8, tzinfo=UTC),
    )
    result = document.reservations[0]

    assert result.departure_date == date(2026, 9, 28)
    assert result.departure_airport == "STL"
    assert result.arrival_airport == "SLC"
    assert result.departure_time_local == "6:55 PM"
    assert result.arrival_time_local == "9:10 PM"


@pytest.mark.asyncio
async def test_model_cannot_overwrite_visible_flight_clock() -> None:
    class FakeVision:
        async def extract_text(self, content: bytes, **_: object) -> str:
            assert content == b"image-bytes"
            return (
                "SFO - STL\nMon, Sep 28\n24 Days Until Check In\n1 of 2\nDL1492\n"
                "Operated by Delta Air Lines\n6:55pm\n9:10pm\nSTL\n3h 15m\nSLC"
            )

    class FakeRunner:
        async def ainvoke(self, _messages):
            return {
                "journey_origin_airport": "SFO",
                "journey_destination_airport": "STL",
                "reservations": [
                    {
                        "kind": "flight",
                        "title": "DL1492",
                        "external_id": "DL1492",
                        "departure_airport": "STL",
                        "arrival_airport": "SLC",
                        "departure_date": "2026-09-28",
                        "starts_at": "2026-09-29T02:55:00Z",
                        "ends_at": "2026-09-29T04:10:00Z",
                    }
                ],
            }

    class FakeStructuredModel:
        def with_structured_output(self, *_: object, **__: object) -> FakeRunner:
            return FakeRunner()

    extractor = ReservationExtractor(
        AttachmentService(vision_model=FakeVision()),
        FakeStructuredModel(),
    )
    document = await extractor.extract_document(
        MessageAttachment(filename="flight.jpg", content_type="image/jpeg"),
        b"image-bytes",
        reference_datetime=datetime(2026, 9, 4, tzinfo=UTC),
    )
    result = document.reservations[0]

    assert result.departure_date == date(2026, 9, 28)
    assert result.departure_time_local == "6:55 PM"
    assert result.arrival_time_local == "9:10 PM"
    assert result.starts_at == datetime(2026, 9, 28, 23, 55, tzinfo=UTC)
    assert result.ends_at == datetime(2026, 9, 29, 3, 10, tzinfo=UTC)


@pytest.mark.asyncio
async def test_model_extracts_every_segment_and_links_passengers_to_each_flight() -> None:
    class FakeModel:
        async def extract_reservations(self, evidence):
            assert "AS1087" in evidence.text
            return {
                "passenger_names": ["Neha Example", "Guest Traveler"],
                "reservations": [
                    {
                        "kind": "flight",
                        "external_id": "AS1087",
                        "departure_airport": "SFO",
                        "arrival_airport": "SEA",
                        "departure_date": "2026-09-03",
                        "starts_at": "2026-09-04T01:00:00Z",
                        "passenger_names": ["Neha Example", "Guest Traveler"],
                    },
                    {
                        "kind": "flight",
                        "external_id": "AS330",
                        "departure_airport": "SEA",
                        "arrival_airport": "JFK",
                        "departure_date": "2026-09-05",
                        "starts_at": "2026-09-05T15:00:00Z",
                        "passenger_names": ["Neha Example"],
                    },
                ],
            }

    extractor = ReservationExtractor(AttachmentService(), FakeModel())
    document = await extractor.extract_document(
        MessageAttachment(filename="itinerary.txt", content_type="text/plain"),
        "AS1087 and AS330 itinerary",
    )

    assert document.passenger_names == ["Neha Example", "Guest Traveler"]
    assert [item.external_id for item in document.reservations] == ["AS1087", "AS330"]
    assert document.reservations[0].passenger_names == ["Neha Example", "Guest Traveler"]
    assert document.reservations[1].passenger_names == ["Neha Example"]
    assert all(item.extraction_method == "model" for item in document.reservations)
    assert all(item.evidence[0].source == "itinerary.txt" for item in document.reservations)


@pytest.mark.asyncio
async def test_image_extraction_keeps_layout_and_rejects_an_unevidenced_year() -> None:
    class FakeVision:
        async def extract_text(self, content: bytes, **_: object) -> str:
            assert content == b"image-bytes"
            return "SFO - STL\n21 Days Until Check In\nDL681\nSFO\nATL"

    class FakeRunner:
        def __init__(self) -> None:
            self.messages = None

        async def ainvoke(self, messages):
            self.messages = messages
            return {
                "journey_origin_airport": "SFO",
                "journey_destination_airport": "STL",
                "journey_starts_on": "2023-09-24",
                "passenger_names": ["null"],
                "reservations": [
                    {
                        "kind": "flight",
                        "external_id": "DL681",
                        "departure_airport": "SFO",
                        "arrival_airport": "ATL",
                        "departure_date": "2023-09-24",
                        "starts_at": "2023-09-25T06:30:00Z",
                    }
                ],
            }

    class FakeStructuredModel:
        def __init__(self, runner: FakeRunner) -> None:
            self.runner = runner

        def with_structured_output(self, *_: object, **__: object) -> FakeRunner:
            return self.runner

    runner = FakeRunner()
    extractor = ReservationExtractor(
        AttachmentService(vision_model=FakeVision()),
        FakeStructuredModel(runner),
    )
    document = await extractor.extract_document(
        MessageAttachment(filename="itinerary.jpg", content_type="image/jpeg"),
        b"image-bytes",
        reference_datetime=datetime(2026, 9, 3, tzinfo=UTC),
    )

    assert document.journey_destination_airport == "STL"
    assert document.journey_starts_on is None
    assert document.passenger_names == []
    assert document.reservations[0].arrival_airport == "ATL"
    assert document.reservations[0].departure_date is None
    assert document.reservations[0].starts_at is None
    assert runner.messages[1][1][1]["type"] == "image_url"


@pytest.mark.asyncio
async def test_rapidocr_filters_low_confidence_lines() -> None:
    class FakeResult:
        txts = ("Flight AS 1087", "noise")
        scores = (0.99, 0.1)

    model = RapidOCRTextModel()
    model._engine = lambda content: FakeResult()

    assert (
        await model.extract_text(b"image", filename="ticket.png", content_type="image/png")
        == "Flight AS 1087"
    )


@pytest.mark.asyncio
async def test_anydoc_converts_supported_document_locally() -> None:
    text = await AnyDocTextModel().extract_text(
        b"flight,AS1087\nroute,SFO to SEA\n",
        filename="ticket.csv",
        content_type="text/csv",
    )

    assert "AS1087" in text
    assert "SFO to SEA" in text


def test_messaging_formatter_keeps_the_four_operator_lines() -> None:
    text = MessagingFormatter().format(
        changed="UA218 arrival",
        affected=[{"title": "Dinner", "status": "impossible"}],
        recommendations=["Move dinner"],
        approval_required=True,
    )
    assert text.startswith("Changed: UA218 arrival.")
    assert "Affected: Dinner — impossible" in text
    assert "Recommendation: Move dinner." in text
    assert "Approval: needed" in text
