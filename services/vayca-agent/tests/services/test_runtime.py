from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import MemorySaver

from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.events import ExternalEvent
from vayca_agent.domain.messages import IncomingEnvelope, MessageAttachment
from vayca_agent.domain.providers import FlightObservation, WeatherForecast
from vayca_agent.graph import GraphDependencies, build_graph
from vayca_agent.providers.errors import ProviderError
from vayca_agent.services import runtime as runtime_module
from vayca_agent.services.reservation_extractor import ReservationExtraction
from vayca_agent.services.runtime import (
    Runtime,
    _attachment_reply,
    _message_input,
    _query_intent,
    _trip_route,
    _weather_location,
)


class _MemoryCoordinator:
    def __init__(self) -> None:
        self.messages: dict[tuple[str, str, str], SimpleNamespace] = {}
        self.events: dict[tuple[str, str, str], SimpleNamespace] = {}
        self.webhooks: dict[tuple[str, str], SimpleNamespace] = {}
        self.attachment_results: list[object] = []
        self.replies: list[str] = []

    def graph_dependencies(self) -> GraphDependencies:
        return GraphDependencies()

    async def persist_message(self, envelope: IncomingEnvelope, *, thread_id: str):
        key = (str(envelope.tenant_id), envelope.provider, envelope.external_message_id)
        row = self.messages.get(key)
        if row is not None:
            return row, False
        row = SimpleNamespace(id=envelope.envelope_id, conversation_id=uuid4())
        self.messages[key] = row
        return row, True

    async def persist_event(self, event: ExternalEvent, *, thread_id: str):
        key = (str(event.tenant_id), event.source_provider, event.external_event_id)
        row = self.events.get(key)
        if row is not None:
            return row, False
        row = SimpleNamespace(id=event.id)
        self.events[key] = row
        return row, True

    async def persist_webhook(self, *, tenant_id, provider, webhook_id, payload):
        key = (str(tenant_id), webhook_id)
        row = self.webhooks.get(key)
        if row is not None:
            return row, False
        row = SimpleNamespace(id=uuid4())
        self.webhooks[key] = row
        return row, True

    async def get_trip(self, tenant_id, user_id, trip_id):
        return None

    async def approval_thread(self, tenant_id, user_id, approval_id):
        return "unused"

    async def record_attachment_extraction(
        self, envelope, message_id, attachment_index, attachment, extraction, **kwargs
    ):
        del kwargs
        self.attachment_results.append(extraction)
        return {"stored": True, "trip_id": "trip-1", "trip_item_id": "item-1"}

    async def send_message_text(self, envelope, text):
        self.replies.append(text)


class _CountingGraph:
    def __init__(self) -> None:
        self.calls = 0
        self.graph = build_graph(MemorySaver(), dependencies=GraphDependencies())

    async def ainvoke(self, state, *, config):
        self.calls += 1
        return await self.graph.ainvoke(state, config=config)


def test_runtime_keeps_factory_settings_for_lab_services():
    settings = SimpleNamespace(
        eval_judge_model="ollama:llama3.2",
        eval_daily_cloud_budget_usd="2.50",
    )
    runtime = Runtime(_MemoryCoordinator(), object(), settings=settings)

    assert runtime.settings is settings


@pytest.mark.asyncio
async def test_private_api_message_cannot_rebind_authenticated_user():
    class Coordinator(_MemoryCoordinator):
        async def resolve_whatsapp_sender(self, envelope):
            raise AssertionError("Only verified webhooks may resolve sender identity")

    envelope = _envelope(uuid4()).model_copy(
        update={"channel": Channel.WHATSAPP, "provider": "whatsapp", "text": "test"}
    )
    runtime = Runtime(Coordinator(), _CountingGraph())
    await runtime.process_message(envelope, thread_id="shared")

    media = envelope.model_copy(
        update={
            "attachments": [
                MessageAttachment(
                    filename="photo.jpg",
                    content_type="image/jpeg",
                    external_id="other-users-provider-media",
                )
            ]
        }
    )
    with pytest.raises(ValueError, match="provider keys"):
        await runtime.process_message(media, thread_id="shared")


@pytest.mark.asyncio
async def test_checkpoint_key_isolates_users_tenants_and_conversations():
    class Graph:
        configs = []

        async def ainvoke(self, state, *, config):
            self.configs.append(config["configurable"]["thread_id"])
            return {"status": "completed"}

    graph = Graph()
    runtime = Runtime(_MemoryCoordinator(), graph)
    first = _envelope(uuid4())
    for envelope in (
        first,
        first.model_copy(update={"user_id": uuid4(), "external_message_id": "second"}),
        first.model_copy(update={"tenant_id": uuid4()}),
    ):
        await runtime.process_message(envelope, thread_id="shared")
    assert len(set(graph.configs)) == 3
    assert all(key.startswith("v2:") for key in graph.configs)


@pytest.mark.asyncio
async def test_greeting_and_unsupported_media_do_not_run_disruption_graph():
    coordinator = _MemoryCoordinator()
    graph = _CountingGraph()
    runtime = Runtime(coordinator, graph)
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "text": "Hi",
        }
    )
    await runtime.process_message(envelope, thread_id="hello")
    assert "Would you like to plan your days" in coordinator.replies[0]
    await runtime.process_webhook(
        provider="whatsapp",
        webhook_id="unsupported",
        payload={},
        envelope=envelope.model_copy(
            update={
                "external_message_id": "unsupported",
                "metadata": {"message_type": "unsupported"},
            }
        ),
        thread_id="hello",
    )
    assert graph.calls == 0
    assert len(coordinator.replies) == 1


@pytest.mark.asyncio
async def test_weather_when_i_go_uses_destination_arrival_date_and_explains_forecast_limit():
    class WeatherCoordinator(_MemoryCoordinator):
        provider_registry = SimpleNamespace(weather=SimpleNamespace(get_weather=lambda: None))

        async def get_weather(self, location, *, date):
            assert location == "STL"
            assert date.isoformat() == "2026-09-25"
            raise ProviderError("DATE_OUTSIDE_SUPPORTED_RANGE", "Too far ahead")

    runtime = Runtime(WeatherCoordinator(), _CountingGraph())
    reply = await runtime._weather_reply(
        "What is the weather when I go",
        {
            "trip": {"destination": "STL", "starts_on": "2026-09-24"},
            "items": [
                {
                    "kind": "flight",
                    "ends_at": "2026-09-25T14:00:00Z",
                    "metadata": {"arrival_airport": "STL"},
                }
            ],
        },
    )
    assert "Sep 25, 2026" in reply
    assert "does not yet have a forecast" in reply


@pytest.mark.asyncio
async def test_batch_retries_undated_first_photo_after_dated_photo(monkeypatch):
    class BatchCoordinator(_MemoryCoordinator):
        ready = False
        linked = []

        async def record_attachment_extraction(
            self, envelope, message_id, index, stored, extraction, **kwargs
        ):
            self.ready = self.ready or extraction.departure_date is not None
            if self.ready:
                self.linked.append(extraction.external_id)
            return {"stored": True, "trip_id": "trip-1" if self.ready else None}

    class Extractor:
        async def extract(self, stored):
            return ReservationExtraction(
                kind=TripItemKind.FLIGHT,
                external_id=stored.filename,
                departure_date=date(2026, 9, 28) if stored.filename == "dated.jpg" else None,
            )

    class Storage:
        async def capture(self, attachment, **kwargs):
            return attachment

        async def aclose(self):
            pass

    monkeypatch.setattr(runtime_module, "_WHATSAPP_BATCH_QUIET_SECONDS", 0.01)
    coordinator = BatchCoordinator()
    runtime = Runtime(coordinator, _CountingGraph(), Storage(), Extractor())
    envelope = _envelope(uuid4()).model_copy(
        update={"channel": Channel.WHATSAPP, "provider": "whatsapp"}
    )
    for filename in ("undated.jpg", "dated.jpg"):
        source = envelope.model_copy(
            update={
                "attachments": [MessageAttachment(filename=filename, content_type="image/jpeg")]
            }
        )
        await runtime._process_attachments(source, SimpleNamespace(id=uuid4()))
    await asyncio.gather(*runtime._attachment_batch_tasks.values())
    assert coordinator.linked == ["dated.jpg", "undated.jpg"]
    assert len(coordinator.replies) == 1
    assert "Photos received: 2" in coordinator.replies[0]
    await runtime.aclose()


def _envelope(tenant_id) -> IncomingEnvelope:
    return IncomingEnvelope(
        tenant_id=tenant_id,
        user_id=uuid4(),
        channel=Channel.TEST,
        provider="test",
        external_message_id="message-1",
        external_thread_id="conversation-1",
        sender="user",
        text="Show my itinerary",
        timestamp=datetime.now(UTC),
        metadata={"request_id": "request-1", "conversation_id": str(uuid4())},
    )


def test_message_input_preserves_inbound_sender_for_graph_replies() -> None:
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "sender": "15555550123",
        }
    )

    state = _message_input(envelope, SimpleNamespace(id=uuid4()), thread_id="whatsapp-thread")

    assert state["payload"]["recipient"] == "15555550123"


@pytest.mark.asyncio
async def test_runtime_persists_before_graph_and_deduplicates_message() -> None:
    coordinator = _MemoryCoordinator()
    graph = _CountingGraph()
    runtime = Runtime(coordinator, graph)
    envelope = _envelope(uuid4())

    first = await runtime.process_message(envelope, thread_id="stable-thread")
    duplicate = await runtime.process_message(envelope, thread_id="stable-thread")

    assert first["status"] == "completed"
    assert duplicate["status"] == "duplicate"
    assert duplicate["duplicate"] is True
    assert graph.calls == 1


@pytest.mark.asyncio
async def test_runtime_persists_webhook_before_normalized_message_and_graph() -> None:
    coordinator = _MemoryCoordinator()
    graph = _CountingGraph()
    runtime = Runtime(coordinator, graph)
    envelope = _envelope(uuid4())

    first = await runtime.process_webhook(
        provider="test",
        webhook_id="delivery-1",
        payload={"text": envelope.text},
        envelope=envelope,
        thread_id="stable-webhook-thread",
    )
    duplicate = await runtime.process_webhook(
        provider="test",
        webhook_id="delivery-1",
        payload={"text": "replayed"},
        envelope=envelope,
        thread_id="stable-webhook-thread",
    )

    assert first["status"] == "completed"
    assert duplicate["status"] == "duplicate"
    assert duplicate["record_type"] == "webhook"
    assert graph.calls == 1


@pytest.mark.asyncio
async def test_runtime_turns_image_into_flight_draft_without_running_disruption_graph() -> None:
    class FakeAttachmentService:
        async def capture(self, attachment, *, storage_key):
            return attachment.model_copy(update={"url": None, "storage_key": storage_key})

        async def aclose(self):
            return None

    class FakeReservationExtractor:
        async def extract(self, attachment):
            return ReservationExtraction(
                kind=TripItemKind.FLIGHT,
                title="AS1087",
                departure_airport="SFO",
                arrival_airport="SEA",
                starts_at=datetime(2026, 9, 3, 18, tzinfo=UTC),
                confidence=0.94,
            )

    coordinator = _MemoryCoordinator()
    graph = _CountingGraph()
    runtime = Runtime(coordinator, graph, FakeAttachmentService(), FakeReservationExtractor())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "attachments": [
                MessageAttachment(
                    filename="boarding-pass.jpg",
                    content_type="image/jpeg",
                    url="https://media.example/boarding-pass.jpg",
                )
            ]
        }
    )

    result = await runtime.process_webhook(
        provider="loopmessage",
        webhook_id="photo-delivery-1",
        payload={"event": "message_inbound"},
        envelope=envelope,
        thread_id="photo-thread",
    )

    assert result["attachments"][0]["trip_item_id"] == "item-1"
    assert "SFO → SEA" in coordinator.replies[0]
    assert "Thu, Sep 3 at 11:00 AM PDT" in coordinator.replies[0]
    assert "2026-09-03T18:00:00" not in coordinator.replies[0]
    assert graph.calls == 0


def test_attachment_reply_renders_a_consolidated_trip_card() -> None:
    reply = _attachment_reply(
        [],
        trip={
            "trip": {
                "destination": "STL",
                "starts_on": "2026-09-24",
                "ends_on": "2026-09-28",
            },
            "items": [
                {
                    "kind": "flight",
                    "external_id": "DL0681",
                    "starts_at": "2026-09-25T06:30:00+00:00",
                    "ends_at": "2026-09-25T11:05:00+00:00",
                    "location": "SFO",
                    "metadata": {
                        "departure_airport": "SFO",
                        "arrival_airport": "ATL",
                    },
                },
                {
                    "kind": "flight",
                    "external_id": "DL1571",
                    "starts_at": "2026-09-25T13:20:00+00:00",
                    "ends_at": "2026-09-25T14:00:00+00:00",
                    "location": "ATL",
                    "metadata": {
                        "departure_airport": "ATL",
                        "arrival_airport": "STL",
                    },
                },
            ],
            "travelers": [],
        },
    )

    assert "*Reconstructed trip*" in reply
    assert "*1. DL0681*  SFO → ATL" in reply
    assert "*2. DL1571*  ATL → STL" in reply
    assert "Connections: 1→2: 2h 15m" in reply
    assert "Saved" not in reply


def test_attachment_reply_explains_unassigned_flight_choice() -> None:
    reply = _attachment_reply(
        [
            ReservationExtraction(
                kind=TripItemKind.FLIGHT,
                external_id="AA1739",
                departure_airport="PHL",
                arrival_airport="STL",
                departure_date=date(2026, 9, 25),
            )
        ],
        assignment_pending=True,
    )

    assert "AA1739  PHL → STL" in reply
    assert "not assigned yet" in reply
    assert "Send “confirm”" not in reply


def test_circular_journey_route_uses_first_leg_destination() -> None:
    origin, destination = _trip_route(
        {"trip": {"destination": "Philadelphia"}},
        [
            {
                "kind": "flight",
                "location": "PHL",
                "metadata": {
                    "departure_airport": "PHL",
                    "arrival_airport": "ORD",
                    "journey_origin_airport": "PHL",
                    "journey_destination_airport": "PHL",
                },
            },
            {
                "kind": "flight",
                "location": "ORD",
                "metadata": {
                    "departure_airport": "ORD",
                    "arrival_airport": "PHL",
                    "journey_origin_airport": "PHL",
                    "journey_destination_airport": "PHL",
                },
            },
        ],
    )

    assert (origin, destination) == ("PHL", "ORD")


def test_status_questions_with_delay_or_cancellation_use_the_live_status_seam() -> None:
    assert _query_intent("Is my flight delayed?") == "status"
    assert _query_intent("What gate is DL435 leaving from?") == "status"
    assert _query_intent("Is it projected on time?") == "status"
    assert _query_intent("DL435 was delayed by two hours") is None


def test_natural_trip_list_questions_use_trip_intent() -> None:
    assert _query_intent("What trips do you remember?") == "trip"
    assert _query_intent("What trips do I have?") == "trip"
    assert _query_intent("Could you flesh out my trip for me?") is None
    assert _query_intent("I'd enjoy a scenic train ride") is None
    assert _query_intent("Will it be rainy?") == "weather"


def test_weather_location_parser_keeps_city_names_and_avoids_common_word_airports() -> None:
    assert _weather_location("forecast for Paris, France") == "Paris, France"
    assert _weather_location("What is the weather in Barcelona tomorrow?") == "Barcelona"
    assert _weather_location("weather for STL") == "STL"


@pytest.mark.asyncio
async def test_whatsapp_photo_replies_are_debounced_into_one_batch() -> None:
    coordinator = _MemoryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    tenant_id = uuid4()
    first = _envelope(tenant_id).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "external_message_id": "photo-1",
        }
    )
    second = first.model_copy(update={"external_message_id": "photo-2"})
    flights = [
        ReservationExtraction(
            kind=TripItemKind.FLIGHT,
            external_id="DL0681",
            departure_airport="SFO",
            arrival_airport="ATL",
        ),
        ReservationExtraction(
            kind=TripItemKind.FLIGHT,
            external_id="DL1571",
            departure_airport="ATL",
            arrival_airport="STL",
        ),
    ]

    original_quiet = runtime_module._WHATSAPP_BATCH_QUIET_SECONDS
    runtime_module._WHATSAPP_BATCH_QUIET_SECONDS = 0
    try:
        runtime._queue_attachment_reply(first, flights[:1], "trip-1")
        runtime._queue_attachment_reply(second, flights[1:], "trip-1")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    finally:
        runtime_module._WHATSAPP_BATCH_QUIET_SECONDS = original_quiet
        await runtime.aclose()

    assert len(coordinator.replies) == 1
    assert "DL0681" in coordinator.replies[0]
    assert "DL1571" in coordinator.replies[0]


@pytest.mark.asyncio
async def test_whatsapp_query_uses_sender_trip_and_provider_data() -> None:
    class FlightProvider:
        name = "airlabs"

        async def observe(self, flight_number, *, departure_date=None):
            assert flight_number == "DL681"
            return FlightObservation(
                flight_number="DL681",
                observed_at=datetime(2026, 9, 3, tzinfo=UTC),
                status="en-route",
                origin_airport="SFO",
                destination_airport="ATL",
                delay_minutes=12,
                source="airlabs",
            )

    class WeatherProvider:
        name = "open-meteo"

        async def forecast(self, latitude, longitude, *, at):
            return WeatherForecast(
                latitude=latitude,
                longitude=longitude,
                forecast_at=at,
                summary="clear sky",
                temperature_c=22,
                precipitation_probability=0.1,
                source="open-meteo",
            )

    class QueryCoordinator(_MemoryCoordinator):
        def __init__(self):
            super().__init__()
            self.provider_registry = SimpleNamespace(
                flight=FlightProvider(), weather=WeatherProvider()
            )

        async def get_latest_trip(self, tenant_id, user_id):
            return {
                "trip": {
                    "destination": "ATL",
                    "starts_on": "2026-09-25",
                    "ends_on": "2026-09-25",
                },
                "items": [
                    {
                        "kind": "flight",
                        "external_id": "DL681",
                        "location": "SFO",
                        "starts_at": "2026-09-25T06:30:00+00:00",
                        "metadata": {
                            "departure_airport": "SFO",
                            "arrival_airport": "ATL",
                        },
                    }
                ],
                "travelers": [],
            }

    coordinator = QueryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "text": "What is DL681 status?",
        }
    )

    result = await runtime.process_message(envelope, thread_id="query-thread")

    assert result["status"] == "completed"
    assert "DL681 status: en-route" in coordinator.replies[0]
    assert "12 min delay" in coordinator.replies[0]

    weather = envelope.model_copy(
        update={
            "external_message_id": "query-weather",
            "text": "weather for ATL",
        }
    )
    await runtime.process_message(weather, thread_id="query-weather-thread")

    assert "Weather for ATL" in coordinator.replies[1]


@pytest.mark.asyncio
async def test_whatsapp_query_clarifies_before_choosing_ambiguous_flight() -> None:
    class TrapFlightProvider:
        def __init__(self):
            self.calls = 0

        async def observe(self, *_args, **_kwargs):
            self.calls += 1
            raise AssertionError("ambiguous flight query must not call the provider")

    provider = TrapFlightProvider()

    class QueryCoordinator(_MemoryCoordinator):
        def __init__(self):
            super().__init__()
            self.provider_registry = SimpleNamespace(flight=provider)
            self.status_calls = []

        async def get_flight_status_by_identifier(self, label, *, departure_date):
            self.status_calls.append((label, departure_date))
            raise AssertionError("ambiguous flight query must not call the coordinator")

        async def get_latest_trip(self, tenant_id, user_id):
            return {
                "trip": {
                    "destination": "SEA",
                    "starts_on": "2026-10-04",
                    "ends_on": "2026-10-04",
                },
                "items": [
                    {
                        "kind": "flight",
                        "external_id": "UA218",
                        "starts_at": "2026-10-04T15:00:00+00:00",
                        "metadata": {
                            "departure_airport": "SFO",
                            "arrival_airport": "SEA",
                            "departure_date": "2026-10-04",
                        },
                    },
                    {
                        "kind": "flight",
                        "external_id": "UA219",
                        "starts_at": "2026-10-04T18:00:00+00:00",
                        "metadata": {
                            "departure_airport": "SEA",
                            "arrival_airport": "YVR",
                            "departure_date": "2026-10-04",
                        },
                    },
                ],
                "travelers": [],
            }

    coordinator = QueryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "text": "Is my flight delayed?",
        }
    )

    result = await runtime.process_message(envelope, thread_id="ambiguous-flight-thread")

    assert result["status"] == "completed"
    assert "more than one flight" in coordinator.replies[0]
    assert "UA218" in coordinator.replies[0]
    assert "UA219" in coordinator.replies[0]
    assert "Which flight should I check?" in coordinator.replies[0]
    assert provider.calls == 0

    unknown = envelope.model_copy(
        update={
            "external_message_id": "ambiguous-flight-unknown",
            "text": "Is UA999 delayed?",
        }
    )
    await runtime.process_message(unknown, thread_id="ambiguous-flight-thread")

    assert "couldn't match UA999" in coordinator.replies[1]
    assert provider.calls == 0
    assert coordinator.status_calls == []

    date_only = envelope.model_copy(
        update={
            "external_message_id": "ambiguous-flight-date",
            "text": "Is my flight delayed on 2026-10-05?",
        }
    )
    await runtime.process_message(date_only, thread_id="ambiguous-flight-thread")

    assert "couldn't match a flight for 2026-10-05" in coordinator.replies[2]
    assert "ON2026" not in coordinator.replies[2]
    assert provider.calls == 0
    assert coordinator.status_calls == []


@pytest.mark.asyncio
async def test_whatsapp_query_uses_explicit_departure_date_to_select_flight() -> None:
    class QueryCoordinator(_MemoryCoordinator):
        def __init__(self):
            super().__init__()
            self.status_calls = []

        async def get_latest_trip(self, tenant_id, user_id):
            return {
                "trip": {"destination": "SEA", "starts_on": "2026-10-04"},
                "items": [
                    {
                        "kind": "flight",
                        "external_id": "UA218",
                        "starts_at": "2026-10-04T15:00:00+00:00",
                        "metadata": {
                            "departure_airport": "SFO",
                            "arrival_airport": "SEA",
                            "departure_date": "2026-10-04",
                        },
                    },
                    {
                        "kind": "flight",
                        "external_id": "UA218",
                        "starts_at": "2026-10-05T15:00:00+00:00",
                        "metadata": {
                            "departure_airport": "SFO",
                            "arrival_airport": "SEA",
                            "departure_date": "2026-10-05",
                        },
                    },
                ],
                "travelers": [],
            }

        async def get_flight_status_by_identifier(self, label, *, departure_date):
            self.status_calls.append((label, departure_date))
            return FlightObservation(
                flight_number=label,
                observed_at=datetime(2026, 10, 5, tzinfo=UTC),
                status="on-time",
                source="synthetic-flight-provider",
            )

    coordinator = QueryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "text": "Is UA218 delayed on 2026-10-05?",
        }
    )

    result = await runtime.process_message(envelope, thread_id="dated-flight-thread")

    assert result["status"] == "completed"
    assert coordinator.status_calls == [("UA218", date(2026, 10, 5))]
    assert "UA218 status: on-time" in coordinator.replies[0]


@pytest.mark.asyncio
async def test_whatsapp_query_requires_departure_date_before_lookup() -> None:
    class QueryCoordinator(_MemoryCoordinator):
        def __init__(self):
            super().__init__()
            self.status_calls = []

        async def get_latest_trip(self, tenant_id, user_id):
            return {
                "trip": {"destination": "SEA", "starts_on": "2026-10-04"},
                "items": [{"kind": "flight", "external_id": "UA218"}],
                "travelers": [],
            }

        async def get_flight_status_by_identifier(self, label, *, departure_date):
            self.status_calls.append((label, departure_date))
            raise AssertionError("undated flight must not call the coordinator")

    coordinator = QueryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "text": "Is UA218 delayed?",
        }
    )

    result = await runtime.process_message(envelope, thread_id="undated-flight-thread")

    assert result["status"] == "completed"
    assert "need its departure date" in coordinator.replies[0]
    assert coordinator.status_calls == []


@pytest.mark.asyncio
async def test_whatsapp_query_accepts_two_letter_code_and_normalizes_provider_fallback() -> None:
    class FlightProvider:
        def __init__(self):
            self.calls = []

        async def observe(self, flight, *, departure_date):
            self.calls.append((flight, departure_date))
            return FlightObservation(
                flight_number=flight,
                observed_at=datetime(2026, 10, 4, tzinfo=UTC),
                status="on-time",
                source="synthetic-flight-provider",
            )

    provider = FlightProvider()

    class QueryCoordinator(_MemoryCoordinator):
        def __init__(self):
            super().__init__()
            self.provider_registry = SimpleNamespace(flight=provider)
            self.status_calls = []

        async def get_latest_trip(self, tenant_id, user_id):
            return {
                "trip": {"destination": "SEA", "starts_on": "2026-10-04"},
                "items": [
                    {
                        "kind": "flight",
                        "title": "AM 218",
                        "starts_at": "2026-10-04T15:00:00+00:00",
                        "metadata": {"departure_date": "2026-10-04"},
                    }
                ],
                "travelers": [],
            }

        async def get_flight_status_by_identifier(self, flight, *, departure_date):
            self.status_calls.append((flight, departure_date))
            return None

    coordinator = QueryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "text": "Is AM218 delayed?",
        }
    )

    result = await runtime.process_message(envelope, thread_id="two-letter-flight-thread")

    assert result["status"] == "completed"
    assert coordinator.status_calls == [("AM218", date(2026, 10, 4))]
    assert provider.calls == [("AM218", date(2026, 10, 4))]
    assert "AM218 status: on-time" in coordinator.replies[0]


@pytest.mark.asyncio
async def test_whatsapp_query_rejects_invalid_departure_date_before_lookup() -> None:
    class QueryCoordinator(_MemoryCoordinator):
        def __init__(self):
            super().__init__()
            self.status_calls = []

        async def get_latest_trip(self, tenant_id, user_id):
            return {
                "trip": {"destination": "SEA", "starts_on": "2026-10-04"},
                "items": [
                    {
                        "kind": "flight",
                        "external_id": "UA218",
                        "starts_at": "2026-10-04T15:00:00+00:00",
                        "metadata": {"departure_date": "2026-10-04"},
                    }
                ],
                "travelers": [],
            }

        async def get_flight_status_by_identifier(self, flight, *, departure_date):
            self.status_calls.append((flight, departure_date))
            raise AssertionError("invalid flight date must not call the coordinator")

    coordinator = QueryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.WHATSAPP,
            "provider": "whatsapp",
            "text": "Is UA218 delayed on 2026-99-99?",
        }
    )

    result = await runtime.process_message(envelope, thread_id="invalid-flight-date-thread")

    assert result["status"] == "completed"
    assert "couldn't parse that departure date" in coordinator.replies[0]
    assert coordinator.status_calls == []


@pytest.mark.asyncio
async def test_mock_lab_queries_never_call_live_flight_or_weather_providers() -> None:
    class TrapFlightProvider:
        async def observe(self, *_args, **_kwargs):
            raise AssertionError("mock lab must not call the flight provider")

    class TrapWeatherProvider:
        async def forecast(self, *_args, **_kwargs):
            raise AssertionError("mock lab must not call the weather provider")

    class MockQueryCoordinator(_MemoryCoordinator):
        def __init__(self):
            super().__init__()
            self.provider_registry = SimpleNamespace(
                flight=TrapFlightProvider(), weather=TrapWeatherProvider()
            )

        async def get_latest_trip(self, tenant_id, user_id):
            return {
                "trip": {"destination": "ATL", "starts_on": "2026-09-25"},
                "items": [
                    {
                        "kind": "flight",
                        "external_id": "DL681",
                        "starts_at": "2026-09-25T06:30:00+00:00",
                        "metadata": {"departure_airport": "SFO", "arrival_airport": "ATL"},
                    }
                ],
                "travelers": [],
            }

    coordinator = MockQueryCoordinator()
    runtime = Runtime(coordinator, _CountingGraph())
    metadata = {
        "request_id": "mock-request",
        "conversation_id": str(uuid4()),
        "agent_lab_mode": "mock",
        "agent_lab_transport": "mock-webhook",
        "mock_webhook": True,
    }
    flight = _envelope(uuid4()).model_copy(
        update={
            "channel": Channel.APP,
            "provider": "private-api",
            "text": "What is DL681 status?",
            "metadata": metadata,
        }
    )
    weather = flight.model_copy(
        update={"external_message_id": "mock-weather", "text": "What is the weather for ATL?"}
    )

    flight_reply = await runtime._answer_trip_query(flight)
    weather_reply = await runtime._answer_trip_query(weather)

    assert "disabled in this synthetic mock run" in flight_reply
    assert "disabled in this synthetic mock run" in weather_reply


@pytest.mark.asyncio
async def test_turn_trace_records_actual_handler_separately_from_selected_route():
    events = []

    class Coordinator(_MemoryCoordinator):
        async def intake_reply(self, envelope):
            return "Ignored the old flight."

        async def record_telemetry(self, envelope, event, **details):
            events.append((event, details))

    runtime = Runtime(Coordinator(), _CountingGraph())
    envelope = _envelope(uuid4()).model_copy(
        update={
            "provider": "private-api",
            "text": "ignore this flight",
        }
    )
    assert await runtime._answer_trip_query(envelope) == "Ignored the old flight."
    assert events[0][0] == "turn_decision"
    assert events[0][1]["route"] == "stop"
    assert events[-1] == ("turn_dispatch", {"handler": "intake_reply", "run_id": None})
