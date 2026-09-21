"""Assembly and invocation facade for the persistence-backed graph runtime."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import PurePath
from time import monotonic
from typing import Any
from uuid import UUID

import airportsdata
from langgraph.types import Command

from vayca_agent.channels.registry import ChannelRegistry, build_channel_registry
from vayca_agent.domain.enums import Channel, TripItemKind
from vayca_agent.domain.events import ExternalEvent
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.domain.providers import FlightObservation, WeatherForecast
from vayca_agent.graph import build_graph, thread_config
from vayca_agent.graph.builder import scoped_thread_id
from vayca_agent.graph.dependencies import GraphDependencies
from vayca_agent.providers.errors import ProviderError
from vayca_agent.providers.registry import ProviderRegistry, build_provider_registry

from .attachment_service import AttachmentService
from .coordinator import ApplicationCoordinator, SessionFactory
from .execution_trace import traced_execution
from .local_extraction import AnyDocTextModel, RapidOCRTextModel
from .reservation_extractor import (
    ReservationDocumentExtraction,
    ReservationExtraction,
    ReservationExtractor,
    local_airport_datetime,
)

# Coordinator-less demos retain the legacy timer; production private messages
# and verified channel webhooks use the durable photo inbox.
_WHATSAPP_BATCH_QUIET_SECONDS = 5.0


@dataclass(slots=True)
class Runtime:
    """Own one coordinator and one checkpointer-backed graph instance."""

    coordinator: ApplicationCoordinator
    graph: Any
    attachment_service: AttachmentService | None = None
    reservation_extractor: ReservationExtractor | None = None
    settings: Any | None = None
    _attachment_batches: dict[
        str, tuple[IncomingEnvelope, list[ReservationExtraction], str | None]
    ] = field(default_factory=dict, init=False, repr=False)
    _attachment_batch_tasks: dict[str, asyncio.Task[None]] = field(
        default_factory=dict, init=False, repr=False
    )
    _attachment_locks: dict[str, asyncio.Lock] = field(default_factory=dict, init=False)
    _attachment_active: dict[str, int] = field(default_factory=dict, init=False)
    _pending_drafts: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict, init=False)
    _batch_counts: dict[str, list[int]] = field(default_factory=dict, init=False)

    @property
    def provider_registry(self) -> ProviderRegistry | None:
        """Expose provider selection to the HTTP/runtime facade without duplicating it."""

        return getattr(self.coordinator, "provider_registry", None)

    @property
    def channel_registry(self) -> ChannelRegistry | None:
        return getattr(self.coordinator, "channel_registry", None)

    async def resolve_whatsapp_sender(self, envelope: IncomingEnvelope) -> IncomingEnvelope:
        resolver = getattr(self.coordinator, "resolve_whatsapp_sender", None)
        return await resolver(envelope) if callable(resolver) else envelope

    async def create_whatsapp_link(self, tenant_id: UUID, user_id: UUID, expected_phone: str):
        from .channel_linking import issue_challenge

        return await issue_challenge(self.coordinator, tenant_id, user_id, expected_phone)

    async def record_whatsapp_status(self, tenant_id, message_id, recipient, status):
        from .outbox import record_whatsapp_status

        return await record_whatsapp_status(
            self.coordinator.session_factory, tenant_id, message_id, recipient, status
        )

    async def get_latest_trip(self, tenant_id: UUID, user_id: UUID) -> Mapping[str, object] | None:
        getter = getattr(self.coordinator, "get_latest_trip", None)
        return await getter(tenant_id, user_id) if callable(getter) else None

    async def get_weather(
        self,
        location: str,
        *,
        date: date | str | None = None,
        days: int = 1,
    ) -> WeatherForecast:
        return await self.coordinator.get_weather(location, date=date, days=days)

    async def get_flight_status(
        self,
        airline_code: str,
        flight_number: str,
        departure_date: date | str,
    ) -> FlightObservation | None:
        return await self.coordinator.get_flight_status(airline_code, flight_number, departure_date)

    async def get_flight_status_by_identifier(
        self,
        flight: str,
        *,
        departure_date: date | str,
    ) -> FlightObservation | None:
        return await self.coordinator.get_flight_status_by_identifier(
            flight, departure_date=departure_date
        )

    def graph_dependencies(self) -> GraphDependencies:
        return self.coordinator.graph_dependencies()

    dependencies = graph_dependencies

    async def process_message(
        self,
        envelope: IncomingEnvelope,
        thread_id: str,
    ) -> Mapping[str, object]:
        from .channel_linking import is_link_command

        if is_link_command(envelope.text):
            raise ValueError("Linking codes must be sent from the expected phone on WhatsApp")
        if any(
            item.storage_key is not None or item.external_id is not None
            for item in envelope.attachments
        ):
            raise ValueError(
                "direct messages must use owned attachment IDs, not storage/provider keys"
            )
        if isinstance(self.coordinator, ApplicationCoordinator):
            from .private_intake import accept

            return await accept(self, envelope, thread_id)
        row, inserted = await self.coordinator.persist_message(envelope, thread_id=thread_id)
        if not inserted:
            return _duplicate_result("message", row, thread_id)
        if envelope.attachments:
            return await self._process_attachments(envelope, row)
        query_reply = await self._trip_query_reply(envelope)
        if query_reply is not None:
            await self.coordinator.send_message_text(envelope, query_reply)
            return {
                "status": "completed",
                "message_id": str(getattr(row, "id", envelope.envelope_id)),
                "response_text": query_reply,
            }
        thread_id = scoped_thread_id(envelope.tenant_id, envelope.user_id, row.conversation_id)
        state = _message_input(envelope, row, thread_id=thread_id)
        result = await self.graph.ainvoke(state, config=thread_config(thread_id))
        return _with_identity(result, message_id=getattr(row, "id", envelope.envelope_id))

    async def process_event(
        self,
        event: ExternalEvent,
        thread_id: str,
    ) -> Mapping[str, object]:
        if isinstance(self.coordinator, ApplicationCoordinator):
            from .private_intake import accept_event

            return await accept_event(self, event)
        row, inserted = await self.coordinator.persist_event(event, thread_id=thread_id)
        if not inserted:
            return _duplicate_result("event", row, thread_id)
        thread_id = scoped_thread_id(event.tenant_id, event.user_id, f"event:{row.id}")
        state = _event_input(event, row, thread_id=thread_id)
        result = await self.graph.ainvoke(state, config=thread_config(thread_id))
        return _with_identity(result, event_id=getattr(row, "id", event.id))

    async def _process_inbox_event(self, envelope, row):
        from .private_intake import PROVIDER

        event = ExternalEvent.model_validate(envelope.metadata["event"])
        thread_id = scoped_thread_id(event.tenant_id, event.user_id, f"event:{row.id}")
        state = _event_input(event, row, thread_id=thread_id)
        state["payload"].update(
            channel=Channel.APP.value, channel_adapter=PROVIDER, recipient=str(event.user_id)
        )
        return await self.graph.ainvoke(state, config=thread_config(thread_id))

    async def get_message_job(self, tenant_id, user_id, work_id):
        from .private_intake import status

        return await status(self.coordinator, tenant_id, user_id, work_id)

    async def get_trip(
        self,
        tenant_id: UUID,
        user_id: UUID,
        trip_id: UUID,
    ) -> Mapping[str, object] | None:
        return await self.coordinator.get_trip(tenant_id, user_id, trip_id)

    async def get_telemetry(self, tenant_id, user_id, limit=50):
        return await self.coordinator.get_telemetry(tenant_id, user_id, limit)

    async def resume_approval(
        self,
        tenant_id: UUID,
        user_id: UUID,
        approval_id: UUID,
        resume: Command,
    ) -> Mapping[str, object]:
        if isinstance(self.coordinator, ApplicationCoordinator):
            from .approval_inbox import accept

            return await accept(self, tenant_id, user_id, approval_id, resume)
        thread_id = await self.coordinator.approval_thread(tenant_id, user_id, approval_id)
        result = await self.graph.ainvoke(resume, config=thread_config(thread_id))
        return _with_identity(result, approval_id=approval_id, thread_id=thread_id)

    async def process_webhook(
        self,
        *,
        provider: str,
        webhook_id: str,
        payload: Mapping[str, object],
        envelope: IncomingEnvelope,
        thread_id: str,
    ) -> Mapping[str, object]:
        from .channel_linking import is_link_command, redact_link_codes, redeem_challenge

        if (
            provider == "whatsapp"
            and envelope.provider == "whatsapp"
            and envelope.channel is Channel.WHATSAPP
            and is_link_command(envelope.text)
        ):
            result = await redeem_challenge(self.coordinator, envelope, webhook_id)
            if result.get("delivery_id"):
                from .outbox import dispatch

                result["delivery_status"] = await dispatch(
                    self.coordinator.session_factory,
                    self.channel_registry,
                    envelope.tenant_id,
                    UUID(result["delivery_id"]),
                )
            return result
        payload = redact_link_codes(dict(payload))
        if isinstance(self.coordinator, ApplicationCoordinator):
            from .inbox import receive

            envelope = await self._resolve_sender(envelope)
            return await receive(
                self.coordinator, envelope, provider, webhook_id, payload, thread_id
            )
        webhook, inserted = await self.coordinator.persist_webhook(
            tenant_id=envelope.tenant_id,
            provider=provider,
            webhook_id=webhook_id,
            payload=payload,
        )
        if not inserted:
            return _duplicate_result("webhook", webhook, thread_id)
        envelope = await self._resolve_sender(envelope)
        row, message_inserted = await self.coordinator.persist_message(
            envelope, thread_id=thread_id
        )
        if not message_inserted:
            return _duplicate_result("message", row, thread_id, webhook_id=webhook_id)
        if envelope.metadata.get("message_type") == "unsupported":
            return {"status": "ignored", "reason": "unsupported_media", "webhook_id": webhook_id}
        if envelope.attachments:
            result = await self._process_attachments(envelope, row)
            return {**result, "webhook_id": webhook_id}
        query_reply = await self._trip_query_reply(envelope)
        if query_reply is not None:
            await self.coordinator.send_message_text(envelope, query_reply)
            return {
                "status": "completed",
                "message_id": str(getattr(row, "id", envelope.envelope_id)),
                "response_text": query_reply,
                "webhook_id": webhook_id,
            }
        thread_id = scoped_thread_id(envelope.tenant_id, envelope.user_id, row.conversation_id)
        state = _message_input(
            envelope,
            row,
            thread_id=thread_id,
            payload={
                "webhook_id": webhook_id,
                "webhook_provider": provider,
                **dict(payload),
            },
        )
        result = await self.graph.ainvoke(state, config=thread_config(thread_id))
        return _with_identity(
            result,
            message_id=getattr(row, "id", envelope.envelope_id),
            webhook_id=webhook_id,
        )

    async def _process_inbox_message(self, envelope, row):
        if envelope.attachments:
            if _is_vision_board_image(envelope):
                from .vision_board_inbox import extract
            else:
                from .photo_inbox import extract

            await extract(self, envelope, row)
            return
        if envelope.metadata.get("message_type") == "unsupported":
            # Meta sends a separate unsupported event for provider-level noise. It is
            # not a user photo and must not be presented as an OCR failure.
            return {"status": "ignored", "reason": "unsupported_message_type"}
        query_reply = await self._trip_query_reply(envelope)
        if query_reply is not None:
            await self.coordinator.send_message_text(envelope, query_reply)
            return
        thread_id = scoped_thread_id(envelope.tenant_id, envelope.user_id, row.conversation_id)
        return await self.graph.ainvoke(
            _message_input(envelope, row, thread_id=thread_id), config=thread_config(thread_id)
        )

    async def _resolve_sender(self, envelope: IncomingEnvelope) -> IncomingEnvelope:
        if not _is_whatsapp(envelope):
            return envelope
        resolver = getattr(self.coordinator, "resolve_whatsapp_sender", None)
        if resolver is None:
            return envelope
        return await resolver(envelope)

    @traced_execution("vayca.agent")
    async def _trip_query_reply(self, envelope: IncomingEnvelope) -> str | None:
        started = monotonic()
        record = getattr(self.coordinator, "record_telemetry", None)
        run_id = None
        start_run = getattr(self.coordinator, "start_agent_run", None)
        finish_run = getattr(self.coordinator, "finish_agent_run", None)
        instrumented = _is_whatsapp(envelope) or envelope.provider == "private-api"
        if callable(start_run) and instrumented and envelope.user_id is not None:
            try:
                run_id = await start_run(
                    envelope,
                    task_type=_query_intent(envelope.text) or "conversation",
                )
                if run_id is not None:
                    envelope = envelope.model_copy(
                        update={
                            "metadata": {
                                **envelope.metadata,
                                "agent_run_id": str(run_id),
                            }
                        }
                    )
            except Exception:
                run_id = None
        try:
            reply = await self._answer_trip_query(envelope)
        except Exception as exc:
            if not getattr(exc, "_vayca_failure_recorded", False):
                try:
                    from vayca_agent.recommendation.failures import (
                        merge_observations,
                        observation_from_exception,
                        primary_observation,
                    )
                    from vayca_agent.services.failure_recorder import record_failure_observations

                    observations = merge_observations(
                        getattr(exc, "_vayca_failure_observations", ()),
                        getattr(exc, "observation", None),
                        observation_from_exception(
                            exc,
                            provider="agent",
                            operation="trip_query",
                            stage="agent",
                            safe_context={"boundary": "trip_query"},
                        ),
                    )
                    primary = primary_observation(observations)
                    await record_failure_observations(
                        self.coordinator,
                        tenant_id=envelope.tenant_id,
                        user_id=envelope.user_id,
                        trip_id=envelope.metadata.get("trip_id")
                        or envelope.metadata.get("active_trip_id"),
                        run_id=run_id,
                        request_id=envelope.envelope_id,
                        observations=observations,
                        terminal_fingerprint=primary.fingerprint if primary else None,
                    )
                except Exception:
                    pass
            if callable(finish_run):
                await finish_run(envelope, run_id, status="failed", text=None)
            if callable(record) and instrumented:
                await record(
                    envelope,
                    "query",
                    status="failed",
                    intent=_query_intent(envelope.text) or "intake",
                    duration_ms=int((monotonic() - started) * 1000),
                    run_id=str(run_id) if run_id else None,
                )
            raise
        if callable(finish_run):
            await finish_run(
                envelope,
                run_id,
                status="completed" if reply is not None else "handed_off",
                text=reply,
            )
        if callable(record) and instrumented:
            await record(
                envelope,
                "query",
                intent=_query_intent(envelope.text) or "intake",
                status="answered" if reply is not None else "graph",
                duration_ms=int((monotonic() - started) * 1000),
                run_id=str(run_id) if run_id else None,
            )
        return reply

    async def _answer_trip_query(self, envelope: IncomingEnvelope) -> str | None:
        """Answer safe read-only WhatsApp queries without invoking the disruption graph."""

        from .booking_evidence import evidence_query
        from .conversation_intent import (
            INTENT_CHOICES,
            ONBOARDING_ACTION_CHOICES,
            clarify,
            classify,
        )
        from .conversation_state import decide_turn

        choice = {
            **INTENT_CHOICES,
            **ONBOARDING_ACTION_CHOICES,
        }.get(str(envelope.metadata.get("interactive_reply_id") or ""))
        if choice:
            envelope = envelope.model_copy(update={"text": choice})

        search = evidence_query(envelope.text)
        intent = "evidence" if search else _query_intent(envelope.text)
        if (
            not _is_whatsapp(envelope) and envelope.provider != "private-api"
        ) or envelope.user_id is None:
            return None
        decision_metadata = await self._turn_state_metadata(envelope)
        decision = decide_turn(envelope.text, decision_metadata)
        record = getattr(self.coordinator, "record_telemetry", None)
        if callable(record):
            await record(
                envelope,
                "turn_decision",
                route=decision.route,
                reason_codes=list(decision.reason_codes),
                pending_question=decision.pending_question,
                selected_trip_id=decision.selected_trip_id,
                superseded=decision.superseded,
                active_flow_id=decision.active_flow_id,
                flow_type=decision.flow_type,
                run_id=envelope.metadata.get("agent_run_id"),
            )

        async def dispatched(reply, handler):
            if callable(record):
                await record(
                    envelope,
                    "turn_dispatch",
                    handler=handler,
                    run_id=envelope.metadata.get("agent_run_id"),
                )
            return reply

        # Existing-trip selection and memory edits are resolved by intake before planning.
        planning_first = bool(
            re.match(r"^\s*accept\s+trip\b", envelope.text, re.I)
        ) or decision.route in {
            "new_trip",
            "trip_creation_answer",
            "planning",
            "planning_or_clarify",
            "pending_answer_candidate",
        }
        if isinstance(self.coordinator, ApplicationCoordinator) and decision.route != "new_trip":
            from .text_reorder import reorder_reply

            reply = await reorder_reply(self.coordinator, envelope, decision_metadata)
            if reply is not None:
                return await dispatched(reply, "reorder_reply")
        plan_attempted = False
        if planning_first and isinstance(self.coordinator, ApplicationCoordinator):
            from .plan_conversation import plan_reply

            plan_attempted = True
            reply = await plan_reply(self.coordinator, envelope)
            if reply is not None:
                return await dispatched(reply, "plan_reply")
        intake = getattr(self.coordinator, "intake_reply", None)
        if callable(intake):
            reply = await intake(envelope)
            if reply is not None:
                return await dispatched(reply, "intake_reply")
        if isinstance(self.coordinator, ApplicationCoordinator) and not plan_attempted:
            from .plan_conversation import plan_reply

            reply = await plan_reply(self.coordinator, envelope)
            if reply is not None:
                return await dispatched(reply, "plan_reply")
        if intent is None:
            from .conversation_learning import learning_candidate

            lab_mock = envelope.metadata.get("agent_lab_mode") == "mock"
            learner = getattr(self.coordinator, "learn_from_message", None)
            learning_attempted = bool(
                not lab_mock
                and getattr(self.coordinator, "learning_model", None)
                and learning_candidate(envelope.text)
            )
            if not lab_mock and callable(learner):
                reply = await learner(envelope)
                if reply is not None:
                    return await dispatched(reply, "learn_from_message")
            if any(
                word in envelope.text.casefold()
                for word in ("delay", "cancel", "missed", "disruption")
            ):
                return None
            if isinstance(self.coordinator, ApplicationCoordinator):
                intent = (
                    None
                    if lab_mock or learning_attempted
                    else await classify(self.coordinator, envelope)
                )
                if intent in {"full_plan", "recommend", "view", "edit", "replan", "create"}:
                    reply = await plan_reply(self.coordinator, envelope, resolved_intent=intent)
                    return await dispatched(
                        reply if reply is not None else await clarify(self.coordinator, envelope),
                        "plan_reply" if reply is not None else "clarify",
                    )
                if intent is None:
                    return await dispatched(await clarify(self.coordinator, envelope), "clarify")
            else:
                return "Would you like to plan your days, find recommendations, or view your trip?"
        selector = getattr(self.coordinator, "get_query_trip", None)
        await dispatched(None, "query:" + str(intent))
        getter = getattr(self.coordinator, "get_latest_trip", None)
        if getter is None:
            return None
        trip = (
            await selector(envelope)
            if callable(selector)
            else await getter(envelope.tenant_id, envelope.user_id)
        )
        record = getattr(self.coordinator, "record_telemetry", None)
        if callable(record):
            await record(
                envelope,
                "trip_selection",
                status="selected" if isinstance(trip, Mapping) else "clarification_or_missing",
                trip_id=str(trip["trip"]["id"]) if isinstance(trip, Mapping) else None,
            )
        if isinstance(trip, str):
            return trip
        provider_options = {"allow_live_providers": False} if _is_mock_lab_message(envelope) else {}
        if trip is None:
            if intent == "weather" and _weather_location(envelope.text):
                return await self._weather_reply(envelope.text, {}, **provider_options)
            return (
                "I haven't reconstructed a trip for this WhatsApp number yet. "
                "Send your booking or boarding-pass photos first."
            )
        if intent == "evidence":
            return await self.coordinator.booking_evidence_reply(
                envelope, trip["trip"]["id"], search
            )
        if intent in {"trip", "travelers", "schedule"}:
            if intent == "travelers":
                travelers = trip.get("travelers")
                names = (
                    [
                        str(item.get("display_name"))
                        for item in travelers
                        if isinstance(item, Mapping) and item.get("display_name")
                    ]
                    if isinstance(travelers, list)
                    else []
                )
                return (
                    "Travelers: " + ", ".join(names)
                    if names
                    else "No traveler names are recorded yet."
                )
            return _trip_reply(trip) or "I have the trip, but no flight legs are recorded yet."
        if intent == "weather":
            return await self._weather_reply(envelope.text, trip, **provider_options)
        return await self._flight_status_reply(envelope.text, trip, **provider_options)

    async def _turn_state_metadata(self, envelope: IncomingEnvelope) -> Mapping[str, Any]:
        """Read the scoped durable flow state before selecting a route."""

        metadata = dict(envelope.metadata or {})
        if not isinstance(self.coordinator, ApplicationCoordinator):
            return metadata
        conversation_id = None
        if metadata.get("conversation_id"):
            try:
                conversation_id = UUID(str(metadata["conversation_id"]))
            except (TypeError, ValueError):
                conversation_id = None
        async with self.coordinator._unit_of_work() as uow:
            repo = uow.repository
            conversation = await repo.find_conversation_for_message(
                envelope.tenant_id,
                owner_user_id=envelope.user_id,
                provider=envelope.provider,
                channel=envelope.channel,
                conversation_id=conversation_id,
                external_thread_id=envelope.external_thread_id,
                reply_to_id=(str(metadata["reply_to_id"]) if metadata.get("reply_to_id") else None),
            )
            if conversation is not None and conversation.owner_user_id == envelope.user_id:
                state = dict(conversation.metadata_json or {})
                for key in ("pending_trip_creation", "itinerary_question", "active_trip_id"):
                    if key in state:
                        metadata[key] = state[key]
            pending = await self.coordinator._pending_trip_message(repo, envelope)
            if pending is not None:
                assignment = (pending.metadata_json or {}).get("pending_trip_assignment")
                if assignment is not None:
                    metadata["pending_trip_assignment"] = assignment
        return metadata

    async def _flight_status_reply(
        self,
        text: str,
        trip: Mapping[str, object],
        *,
        allow_live_providers: bool = True,
    ) -> str:
        raw_items = trip.get("items")
        items = (
            [
                item
                for item in raw_items
                if isinstance(item, Mapping) and str(item.get("kind") or "") == "flight"
            ]
            if isinstance(raw_items, list)
            else []
        )
        requested = _flight_code(text)
        if not items:
            return "I have no flight legs recorded for this trip yet."
        requested_date, invalid_requested_date = _flight_date(text)
        if invalid_requested_date:
            return (
                "I couldn't parse that departure date. "
                "Send it as YYYY-MM-DD so I can check the right flight."
            )
        matches = [
            candidate
            for candidate in items
            if requested
            and requested
            in {
                str(candidate.get("external_id") or "").replace(" ", "").upper(),
                str(candidate.get("title") or "").replace(" ", "").upper(),
            }
        ]
        if requested_date is not None:
            matches = [
                candidate
                for candidate in (matches if requested else items)
                if _item_departure_date(candidate) == requested_date
            ]
        if requested:
            if len(matches) != 1:
                return _flight_selection_reply(
                    matches or items,
                    requested=requested,
                    requested_date=requested_date,
                    matched=bool(matches),
                )
            item = matches[0]
        elif requested_date is not None:
            if len(matches) != 1:
                return _flight_selection_reply(
                    matches or items,
                    requested=None,
                    requested_date=requested_date,
                    matched=bool(matches),
                )
            item = matches[0]
        elif len(matches) == 1:
            item = matches[0]
        elif len(items) == 1:
            item = items[0]
        else:
            return _flight_selection_reply(items, requested=None)
        label = _item_label(item)
        identifier = _flight_code(label)
        if identifier is None:
            return (
                f"✈️ I have {label}, but I need its flight number before checking live status. "
                "Send the airline code and number."
            )
        departure_date = _item_departure_date(item)
        if departure_date is None:
            return (
                f"✈️ I have {label}, but I need its departure date before checking live status. "
                "Send the date as YYYY-MM-DD."
            )
        if not allow_live_providers:
            return (
                f"✈️ {label} live status is disabled in this synthetic mock run. "
                "Stored trip details are unchanged."
            )
        observation = None
        service_getter = getattr(self.coordinator, "get_flight_status_by_identifier", None)
        if callable(service_getter) and departure_date is not None:
            try:
                observation = await service_getter(identifier, departure_date=departure_date)
            except Exception:
                observation = None
        if observation is None:
            provider = getattr(getattr(self.coordinator, "provider_registry", None), "flight", None)
            if provider is not None:
                try:
                    observation = await provider.observe(identifier, departure_date=departure_date)
                except Exception:
                    observation = None
        origin, destination = _item_route_values(item)
        if observation is not None:
            origin = observation.origin_airport or origin
            destination = observation.destination_airport or destination
            status = observation.status
            if observation.cancelled:
                status = "cancelled"
            elif observation.diverted:
                status = "diverted"
            line = f"✈️ {observation.flight_number} status: {status}"
            if observation.delay_minutes:
                line += f" ({observation.delay_minutes} min delay)"
            if origin or destination:
                line += f"\n{' → '.join(value for value in (origin, destination) if value)}"
            when = observation.departure_at or observation.arrival_at
            if when:
                line += f"\nLatest timing: {when:%a, %b %-d at %-I:%M %p UTC}"
            if observation.departure_gate or observation.arrival_gate:
                line += (
                    f"\nGates: {observation.departure_gate or '—'} "
                    f"→ {observation.arrival_gate or '—'}"
                )
            return line + f"\nSource: {observation.source}"
        route = " → ".join(value for value in (origin, destination) if value)
        stored_timing = _item_timing(item)
        return (
            f"✈️ {label} live status is unavailable right now."
            + (f"\n{route}" if route else "")
            + (f"\nStored timing: {stored_timing}" if stored_timing else "")
            + "\nTry again shortly; the trip record is still safe."
        )

    async def _weather_reply(
        self,
        text: str,
        trip: Mapping[str, object],
        *,
        allow_live_providers: bool = True,
    ) -> str:
        location = _weather_location(text) or _trip_destination(trip)
        target_date = _weather_date(text)
        if target_date is None and any(
            word in text.casefold()
            for word in ("when i", "my trip", "get there", "arrive", "during")
        ):
            target_date = _trip_arrival_date(trip, location)
        if not allow_live_providers:
            return (
                "Weather lookups are disabled in this synthetic mock run. "
                "Stored trip details are unchanged."
            )
        provider = getattr(getattr(self.coordinator, "provider_registry", None), "weather", None)
        if provider is None:
            return "Weather is unavailable right now. Your trip details are still saved."
        try:
            getter = getattr(self.coordinator, "get_weather", None)
            if callable(getattr(provider, "get_weather", None)) and callable(getter) and location:
                forecast = await getter(location, date=target_date)
            else:
                code = _airport_code(text) or location
                coordinates = _airport_coordinates(code)
                if not code or coordinates is None:
                    return (
                        "Tell me a destination or airport code (for example, Barcelona or STL) "
                        "so I can check weather."
                    )
                forecast = await provider.forecast(
                    coordinates[0],
                    coordinates[1],
                    at=(
                        datetime.combine(target_date, datetime.min.time(), tzinfo=UTC)
                        if target_date
                        else datetime.now(UTC)
                    ),
                )
        except ProviderError as exc:
            if exc.code == "DATE_OUTSIDE_SUPPORTED_RANGE":
                return (
                    (
                        f"Your trip reaches {location} on {target_date:%b %d, %Y}. "
                        "The weather provider does not yet have a forecast for that date. "
                        "Ask again closer to departure, or ask for today's weather."
                    )
                    if target_date
                    else exc.message
                )
            return f"Weather for {location} is unavailable right now: {exc.message}"
        except Exception:
            return (
                f"I couldn't reach the weather provider for {location or 'that location'} "
                "right now."
            )
        return _weather_card(location or "destination", forecast) + (
            f"\nForecast date: {target_date:%b %d, %Y}" if target_date else "\nCurrent weather"
        )

    async def _process_attachments(
        self,
        envelope: IncomingEnvelope,
        row: Any,
    ) -> Mapping[str, object]:
        if not _is_whatsapp(envelope):
            return await self._extract_attachments(envelope, row)
        key = _attachment_batch_key(envelope)
        self._attachment_active[key] = self._attachment_active.get(key, 0) + 1
        lock = self._attachment_locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                return await self._extract_attachments(envelope, row)
        finally:
            self._attachment_active[key] -= 1
            if not self._attachment_active[key]:
                self._attachment_active.pop(key)
                self._attachment_locks.pop(key)

    async def _extract_attachments(
        self, envelope: IncomingEnvelope, row: Any
    ) -> Mapping[str, object]:
        if self.attachment_service is None or self.reservation_extractor is None:
            text = "I saved your message, but photo extraction is not configured yet."
            await self.coordinator.send_message_text(envelope, text)
            return {"status": "completed", "message_id": str(row.id), "attachments": []}

        results: list[Mapping[str, object]] = []
        extractions: list[ReservationExtraction] = []
        for index, incoming in enumerate(envelope.attachments):
            try:
                safe_name = PurePath(incoming.filename).name or f"attachment-{index + 1}"
                if incoming.storage_key is not None:
                    raise ValueError("external storage keys are not accepted")
                content = None
                if incoming.attachment_id is not None:
                    incoming = await self.coordinator.owned_attachment(
                        envelope.tenant_id, envelope.user_id, incoming.attachment_id
                    )
                elif incoming.external_id:
                    registry = getattr(self.coordinator, "channel_registry", None)
                    adapter_name = str(
                        envelope.metadata.get("channel_adapter") or envelope.provider
                    )
                    adapter = registry.get(adapter_name) if registry is not None else None
                    downloader = getattr(adapter, "download_attachment", None)
                    if downloader is not None:
                        downloaded = await downloader(incoming.external_id)
                        content = downloaded.content
                        incoming = incoming.model_copy(
                            update={
                                "content_type": downloaded.content_type,
                                "size_bytes": downloaded.size_bytes,
                            }
                        )
                storage_key = f"{envelope.tenant_id}/messages/{row.id}/{index}-{safe_name}"
                if incoming.attachment_id is not None and incoming.storage_key is not None:
                    stored = incoming
                elif content is None:
                    stored = await self.attachment_service.capture(
                        incoming,
                        storage_key=storage_key,
                    )
                else:
                    stored = await self.attachment_service.capture(
                        incoming,
                        storage_key=storage_key,
                        content=content,
                    )
                extract_document = getattr(self.reservation_extractor, "extract_document", None)
                if extract_document is None:
                    extraction = await self.reservation_extractor.extract(stored)
                    document = ReservationDocumentExtraction(
                        passenger_names=extraction.passenger_names,
                        reservations=[extraction],
                    )
                else:
                    if isinstance(self.reservation_extractor, ReservationExtractor):
                        document = await extract_document(
                            stored,
                            reference_datetime=envelope.timestamp,
                            model_metadata=envelope.metadata,
                        )
                    else:
                        document = await extract_document(
                            stored,
                            reference_datetime=envelope.timestamp,
                        )
                reservations = document.reservations or [ReservationExtraction()]
                for segment_index, extraction in enumerate(reservations):
                    extraction, observation, enrichment_status = await self._enrich_flight(
                        extraction
                    )
                    result = await self.coordinator.record_attachment_extraction(
                        envelope,
                        row.id,
                        index,
                        stored,
                        extraction,
                        segment_index=segment_index,
                        document_passenger_names=document.passenger_names,
                        journey_origin_airport=document.journey_origin_airport,
                        journey_destination_airport=document.journey_destination_airport,
                        journey_starts_on=document.journey_starts_on,
                        journey_ends_on=document.journey_ends_on,
                        provider_observation=observation,
                        enrichment_status=enrichment_status,
                    )
                    results.append(result)
                    extractions.append(extraction)
                    if (
                        _is_whatsapp(envelope)
                        and extraction.kind is TripItemKind.FLIGHT
                        and not result.get("trip_id")
                    ):
                        self._pending_drafts.setdefault(_attachment_batch_key(envelope), []).append(
                            (envelope, row.id, index, stored, extraction, segment_index)
                        )
            except Exception:  # Provider download and model failures become a safe user retry.
                results.append({"stored": False, "trip_id": None, "trip_item_id": None})

        trip: Mapping[str, object] | None = None
        trip_id = next(
            (str(result.get("trip_id")) for result in results if result.get("trip_id")),
            None,
        )
        if trip_id and envelope.user_id is not None:
            try:
                trip = await self.coordinator.get_trip(
                    envelope.tenant_id,
                    envelope.user_id,
                    UUID(trip_id),
                )
            except ValueError:
                # In-memory seams use labels such as ``trip-1``; the persisted coordinator
                # returns UUIDs and supplies the consolidated card in production.
                trip = None
        if _is_whatsapp(envelope):
            counts = self._batch_counts.setdefault(_attachment_batch_key(envelope), [0, 0])
            counts[0] += len(envelope.attachments)
            counts[1] += sum(not result.get("stored") for result in results)
            self._queue_attachment_reply(envelope, extractions, trip_id)
        else:
            text = _attachment_reply(extractions, trip=trip)
            await self.coordinator.send_message_text(envelope, text)
        return {
            "status": "completed",
            "message_id": str(row.id),
            "attachments": results,
        }

    def _queue_attachment_reply(
        self,
        envelope: IncomingEnvelope,
        extractions: list[ReservationExtraction],
        trip_id: str | None,
    ) -> None:
        key = _attachment_batch_key(envelope)
        previous = self._attachment_batches.get(key)
        batch_extractions = list(extractions) if previous is None else previous[1] + extractions
        self._attachment_batches[key] = (
            envelope,
            batch_extractions,
            trip_id or (previous[2] if previous else None),
        )
        pending = self._attachment_batch_tasks.get(key)
        if pending is not None:
            pending.cancel()
        self._attachment_batch_tasks[key] = asyncio.create_task(self._flush_attachment_batch(key))

    async def _flush_attachment_batch(self, key: str) -> None:
        try:
            await asyncio.sleep(_WHATSAPP_BATCH_QUIET_SECONDS)
            while self._attachment_active.get(key, 0):
                await asyncio.sleep(_WHATSAPP_BATCH_QUIET_SECONDS)
        except asyncio.CancelledError:
            return
        batch = self._attachment_batches.pop(key, None)
        self._attachment_batch_tasks.pop(key, None)
        if batch is None:
            return
        envelope, extractions, trip_id = batch
        unresolved = 0
        for pending in self._pending_drafts.pop(key, []):
            source, message_id, index, stored, extraction, segment = pending
            result = await self.coordinator.record_attachment_extraction(
                source, message_id, index, stored, extraction, segment_index=segment
            )
            trip_id = str(result["trip_id"]) if result.get("trip_id") else trip_id
            unresolved += not bool(result.get("trip_id"))
        trip: Mapping[str, object] | None = None
        if trip_id and envelope.user_id is not None:
            try:
                trip = await self.coordinator.get_trip(
                    envelope.tenant_id, envelope.user_id, UUID(trip_id)
                )
            except ValueError:
                trip = None
        question_getter = getattr(self.coordinator, "pending_trip_question", None)
        question = await question_getter(envelope) if callable(question_getter) else None
        text = question or _attachment_reply(extractions, trip=trip)
        home_prompt = getattr(self.coordinator, "home_base_prompt", None)
        if not question and callable(home_prompt):
            prompt = await home_prompt(envelope)
            if prompt:
                text += "\n\n" + prompt
        counts = self._batch_counts.pop(key, [0, 0])
        if counts[0]:
            text += f"\n\nPhotos received: {counts[0]}"
        if counts[1] or unresolved:
            text += (
                f"\nNeeds attention: {counts[1]} unreadable photo(s), "
                f"{unresolved} unlinked flight(s). Send a clearer image or its date."
            )
        await self.coordinator.send_message_text(envelope, text)

    async def _enrich_flight(
        self, extraction: ReservationExtraction
    ) -> tuple[ReservationExtraction, FlightObservation | None, str]:
        if extraction.kind is None or extraction.kind.value != "flight":
            return extraction, None, "not_applicable"
        if not extraction.external_id:
            return extraction, None, "missing_flight_number"
        registry = getattr(self.coordinator, "provider_registry", None)
        provider = registry.flight if registry is not None else None
        if provider is None:
            return extraction, None, "provider_unavailable"
        departure_date = extraction.departure_date
        if departure_date is None and extraction.starts_at is not None:
            departure_date = local_airport_datetime(
                extraction.starts_at, extraction.departure_airport
            ).date()
        try:
            service_getter = getattr(self.coordinator, "get_flight_status_by_identifier", None)
            if callable(service_getter) and departure_date is not None:
                observation = await service_getter(
                    extraction.external_id, departure_date=departure_date
                )
            else:
                observation = await provider.observe(
                    extraction.external_id, departure_date=departure_date
                )
        except Exception:
            return extraction, None, "lookup_failed"
        if observation is None:
            return extraction, None, "not_found"
        route_conflict = bool(
            extraction.departure_airport
            and observation.origin_airport
            and extraction.departure_airport != observation.origin_airport
        ) or bool(
            extraction.arrival_airport
            and observation.destination_airport
            and extraction.arrival_airport != observation.destination_airport
        )
        if route_conflict:
            return extraction, observation, "route_conflict"
        preserve_date_context = extraction.departure_date is None and bool(
            extraction.departure_time_local or extraction.arrival_time_local
        )
        merged = extraction.model_copy(
            update={
                "departure_airport": extraction.departure_airport or observation.origin_airport,
                "arrival_airport": extraction.arrival_airport or observation.destination_airport,
                "starts_at": (
                    extraction.starts_at
                    or (None if preserve_date_context else observation.scheduled_departure_at)
                ),
                "ends_at": (
                    extraction.ends_at
                    or (None if preserve_date_context else observation.scheduled_arrival_at)
                ),
            }
        )
        return merged, observation, "matched"

    async def aclose(self) -> None:
        tasks = list(self._attachment_batch_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._attachment_batch_tasks.clear()
        self._attachment_batches.clear()
        if self.attachment_service is not None:
            await self.attachment_service.aclose()
        close_coordinator = getattr(self.coordinator, "aclose", None)
        if close_coordinator is not None:
            result = close_coordinator()
            if asyncio.iscoroutine(result):
                await result
        else:
            client = getattr(self.coordinator, "recommendation_client", None)
            if client is not None:
                await client.close()


RuntimeFacade = Runtime


def create_runtime(
    settings: Any,
    session_factory: SessionFactory,
    unit_of_work_factory: Any,
    checkpointer: Any,
    channel_registry: ChannelRegistry | None = None,
    *,
    provider_registry: ProviderRegistry | None = None,
    **service_overrides: Any,
) -> Runtime:
    """Build a graph runtime from API-owned resources and injected seams."""

    from vayca_agent.config import validate_runtime_settings
    from vayca_agent.recommendation import (
        load_freshness_policies,
        load_policy,
        validate_default_packs,
    )

    lab_only = bool(getattr(settings, "agent_lab_only", False))
    validate_runtime_settings(settings, private_api=True, lab_only=lab_only)
    validate_default_packs()
    load_policy(getattr(settings, "recommendation_policy", "PROVEN_ONLY"))
    load_freshness_policies()
    providers = provider_registry or build_provider_registry(settings, lab_only=lab_only)
    channels = channel_registry or build_channel_registry(settings)
    coordinator = ApplicationCoordinator(
        session_factory,
        provider_registry=providers,
        channel_registry=channels,
        unit_of_work_factory=unit_of_work_factory,
        onboarding_flow_id=getattr(settings, "whatsapp_onboarding_flow_id", None),
        preference_flow_id=getattr(settings, "whatsapp_preference_flow_id", None),
        recommendation_flow_id=getattr(settings, "whatsapp_recommendation_flow_id", None),
        itinerary_base_url=getattr(settings, "itinerary_base_url", None),
        google_maps_embed_api_key=getattr(settings, "google_maps_embed_api_key", None),
        recommendation_backend=getattr(settings, "recommendation_provider", "web"),
        recommendation_policy=getattr(settings, "recommendation_policy", "PROVEN_ONLY"),
        recommendation_provider_call_budget=getattr(
            settings, "recommendation_provider_call_budget", 12
        ),
        recommendation_cache_ttl_seconds=getattr(settings, "recommendation_cache_ttl_seconds", 300),
        recommendation_cache_max_entries=getattr(settings, "recommendation_cache_max_entries", 256),
        **service_overrides,
    )
    if coordinator.recommendation_backend in {
        "google_places",
        "overture_google",
        "google_grounding",
    }:
        places_key = getattr(settings, "google_places_api_key", None)
        if not places_key:
            raise ValueError("GOOGLE_PLACES_API_KEY is required for Google Places recommendations")
        from vayca_agent.recommendation import (
            CachedPlaceProvider,
            GooglePlacesProvider,
            GoogleRoutesProvider,
            OvertureGooglePlaceProvider,
            OverturePlaceProvider,
        )

        google_places = GooglePlacesProvider(places_key.get_secret_value())
        if coordinator.recommendation_backend == "google_grounding":
            from vayca_agent.recommendation.grounding import GoogleGroundingProvider

            grounding_key = getattr(settings, "google_maps_grounding_api_key", None)
            if not grounding_key:
                raise ValueError("GOOGLE_MAPS_GROUNDING_API_KEY is required for Grounding Lite")
            provider = GoogleGroundingProvider(
                grounding_key.get_secret_value(),
                google_places,
                verification_budget=getattr(settings, "grounding_verification_budget", 2),
            )
        elif coordinator.recommendation_backend == "overture_google":
            overture_url = getattr(settings, "overture_places_base_url", None)
            if not overture_url:
                raise ValueError("OVERTURE_PLACES_BASE_URL is required for Overture discovery")
            provider = OvertureGooglePlaceProvider(
                OverturePlaceProvider(overture_url),
                google_places,
            )
        else:
            provider = google_places
        coordinator.place_provider = CachedPlaceProvider(
            provider,
            ttl_seconds=0
            if coordinator.recommendation_backend == "google_grounding"
            else coordinator.recommendation_cache_ttl_seconds,
            max_entries=coordinator.recommendation_cache_max_entries,
        )
        if getattr(settings, "google_routes_enabled", False):
            coordinator.routing_provider = GoogleRoutesProvider(places_key.get_secret_value())
    if (
        getattr(settings, "google_routes_enabled", False)
        and getattr(coordinator.routing_provider, "verified", False) is not True
    ):
        places_key = getattr(settings, "google_places_api_key", None)
        if not places_key:
            raise ValueError("GOOGLE_PLACES_API_KEY is required for Google Routes")
        from vayca_agent.recommendation import GoogleRoutesProvider

        coordinator.routing_provider = GoogleRoutesProvider(places_key.get_secret_value())
    model = None
    from vayca_agent.config import ModelFactory

    has_openai = bool(getattr(settings, "openai_api_key", None))
    configured_roles = ("fast", "balanced", "reasoning")
    has_ollama = any(
        str(settings.model_for(role)).partition(":")[0] == "ollama" for role in configured_roles
    )
    if has_openai or has_ollama:
        from .modeling import (
            LangChainProvider,
            ModelRouter,
            ModelTier,
            OpenAIProvider,
            RoutedVisionTextModel,
        )

        if has_openai:
            from openai import AsyncOpenAI

            recommendation_client = AsyncOpenAI(
                api_key=settings.openai_api_key.get_secret_value(), timeout=25, max_retries=0
            )
            coordinator.recommendation_client = recommendation_client
            coordinator.recommendation_provider = OpenAIProvider(
                recommendation_client, getattr(settings, "recommendation_model", "gpt-4.1-mini")
            )
            coordinator.recommendation_model = getattr(
                settings, "recommendation_model", "gpt-4.1-mini"
            )
        factory = ModelFactory(settings)

        def role_model(role, **options):
            configured = str(settings.model_for(role))
            if configured.partition(":")[0] == "ollama" or has_openai:
                return factory.create(role, **options)
            return None

        fast_model = coordinator.planning_model or role_model(
            "fast", max_tokens=800, max_retries=0, timeout=20
        )
        balanced_model = role_model("balanced", max_tokens=1000, max_retries=0, timeout=25)
        reasoning_model = role_model("reasoning", max_tokens=1400, max_retries=0, timeout=35)
        coordinator.planning_model = fast_model
        coordinator.learning_model = coordinator.learning_model or role_model(
            "fast", max_tokens=250, max_retries=0, timeout=15
        )

        def provider_for(model_value, configured):
            if model_value is None:
                return None
            if hasattr(model_value, "generate_structured"):
                return model_value
            return LangChainProvider(
                model_value,
                name=configured.partition(":")[0] or "openai",
                model_id=configured,
            )

        model_providers = {
            tier: provider
            for tier, model_value, configured in (
                (ModelTier.FAST, fast_model, settings.model_for_tier("fast")),
                (ModelTier.BALANCED, balanced_model, settings.model_for_tier("balanced")),
                (ModelTier.REASONING, reasoning_model, settings.model_for_tier("reasoning")),
            )
            if (provider := provider_for(model_value, configured)) is not None
        }
        if model_providers:
            coordinator.model_router = ModelRouter(
                model_providers,
                observer=coordinator.record_model_call,
            )
    if has_openai and getattr(settings, "openai_extraction_fallback", True):
        model = ModelFactory(settings).create("extractor")
    document_parser = AnyDocTextModel()
    fallback_vision_model = (
        RoutedVisionTextModel(coordinator.model_router)
        if coordinator.model_router is not None
        else model
    )
    attachment_hosts = {
        host.strip()
        for host in str(getattr(settings, "attachment_allowed_hosts", "") or "").split(",")
        if host.strip()
    }
    attachment_service = AttachmentService(
        storage=providers.storage,
        text_model=document_parser,
        vision_model=RapidOCRTextModel(),
        vision_fallback_model=fallback_vision_model,
        pdf_text_model=document_parser,
        allowed_download_hosts=attachment_hosts or None,
    )
    reservation_extractor = ReservationExtractor(
        attachment_service, model, router=coordinator.model_router
    )
    graph = build_graph(checkpointer=checkpointer, dependencies=coordinator.graph_dependencies())
    return Runtime(
        coordinator=coordinator,
        graph=graph,
        attachment_service=attachment_service,
        reservation_extractor=reservation_extractor,
        settings=settings,
    )


build_runtime = create_runtime


def build_graph_dependencies(
    session_factory: SessionFactory,
    *,
    provider_registry: ProviderRegistry | None = None,
    channel_registry: ChannelRegistry | None = None,
    **service_overrides: Any,
) -> GraphDependencies:
    """Build graph callbacks backed by one injected runtime configuration."""

    coordinator = ApplicationCoordinator(
        session_factory,
        provider_registry=provider_registry,
        channel_registry=channel_registry,
        **service_overrides,
    )
    return coordinator.graph_dependencies()


create_graph_dependencies = build_graph_dependencies


def _attachment_reply(
    extractions: list[ReservationExtraction],
    *,
    trip: Mapping[str, object] | None = None,
    assignment_pending: bool = False,
) -> str:
    if trip is not None:
        rendered = _trip_reply(trip)
        if rendered is not None:
            return rendered

    flights = [
        item for item in extractions if item.kind is not None and item.kind.value == "flight"
    ]
    if not flights:
        return (
            "I couldn't read flight details from this photo yet. "
            "Send a clearer screenshot showing the flight number, airports, and departure time."
        )

    return _flight_card(flights, assignment_pending=assignment_pending)


def _is_whatsapp(envelope: IncomingEnvelope) -> bool:
    return envelope.channel is Channel.WHATSAPP or envelope.provider.casefold() == "whatsapp"


def _is_mock_lab_message(envelope: IncomingEnvelope) -> bool:
    metadata = envelope.metadata or {}
    return (
        metadata.get("mock_webhook") is True
        or metadata.get("agent_lab_transport") == "mock-webhook"
    )


def _is_vision_board_image(envelope: IncomingEnvelope) -> bool:
    if not envelope.attachments:
        return False
    from .vision_board_inbox import image_intent

    return image_intent(envelope.text)


def _query_intent(text: str) -> str | None:
    lowered = text.casefold()
    disruption_signal = any(
        word in lowered for word in ("delay", "delayed", "cancel", "missed", "disruption")
    )
    question = "?" in text or lowered.lstrip().startswith(
        ("is ", "are ", "what ", "where ", "when ", "will ", "can ")
    )
    from .trip_intake import trip_number

    if trip_number(text) is not None and not any(
        word in lowered for word in ("status", "weather", "forecast")
    ):
        return "trip"
    if disruption_signal and not question:
        return None

    if re.search(r"\b(?:weather|forecast|rain(?:y|ing)?|temperatures?|snow(?:y|ing)?)\b", lowered):
        return "weather"
    if any(word in lowered for word in ("traveler", "travellers", "passenger", "who is")):
        return "travelers"
    if any(word in lowered for word in ("when", "what time")) and "flight" in lowered:
        return "schedule"
    status_clues = (
        "status",
        "where is my flight",
        "flight status",
        "live flight",
        "on time",
        "projected",
        "expected",
        "boarding",
        "gate",
        "departure",
        "arrival",
    )
    if (question and ("flight" in lowered or any(word in lowered for word in status_clues))) or (
        _flight_code(text) or any(word in lowered for word in status_clues)
    ):
        return "status"
    if (
        lowered.strip().rstrip(".!?") in {"my trip", "my trips"}
        or re.search(
            r"\b(?:what|which|where|when|show|list|summarize|recap)\b.{0,45}\btrips?\b", lowered
        )
        or any(
            word in lowered
            for word in (
                "itinerary",
                "what trip",
                "which trip",
                "remember my trip",
                "do you remember",
                "list trips",
                "show trips",
                "trip summary",
                "flight legs",
                "what's next",
                "whats next",
                "my flights",
                "what are my flights",
                "show flights",
            )
        )
    ):
        return "trip"
    return None


_FLIGHT_CODE = re.compile(r"\b([A-Z]{2,3})\s*[- ]?\s*(\d{1,4})\b", re.IGNORECASE)
_FLIGHT_DATE = re.compile(r"\b20\d{2}-\d{2}-\d{2}\b")


def _flight_code(text: str) -> str | None:
    date_starts = {match.start() for match in _FLIGHT_DATE.finditer(text)}
    for match in _FLIGHT_CODE.finditer(text):
        if any(match.start() <= start < match.end() for start in date_starts):
            continue
        return f"{match.group(1).upper()}{match.group(2)}"
    return None


def _flight_date(text: str) -> tuple[date | None, bool]:
    match = _FLIGHT_DATE.search(text)
    if match is None:
        return None, False
    try:
        return date.fromisoformat(match.group(0)), False
    except ValueError:
        return None, True


def _flight_selection_reply(
    items: list[Mapping[str, object]],
    *,
    requested: str | None,
    requested_date: date | None = None,
    matched: bool | None = None,
) -> str:
    if requested_date is not None and matched is False:
        target = f"{requested} on {requested_date}" if requested else str(requested_date)
        prompt = f"I couldn't match a flight for {target} on this trip."
    elif requested and matched is False:
        prompt = f"I couldn't match {requested} to a flight on this trip."
    elif requested_date is not None:
        prompt = f"I found more than one flight on {requested_date} on this trip."
    elif requested:
        prompt = f"I found more than one {requested} on this trip."
    else:
        prompt = "I found more than one flight on this trip."
    lines = [f"✈️ {prompt}", "Which flight should I check?"]
    for index, item in enumerate(items, start=1):
        details = [_item_label(item)]
        route = _item_route(item)
        departure_date = _item_departure_date(item)
        if route:
            details.append(route)
        if departure_date is not None:
            details.append(departure_date.isoformat())
        lines.append(f"{index}. {' · '.join(details)}")
    lines.append("Reply with the flight number and date if needed.")
    return "\n".join(lines)


def _airport_code(text: str) -> str | None:
    airports = _airport_index()
    explicit = re.search(r"\b(?:for|at|in|near)\s+([A-Za-z]{3})\b", text, re.IGNORECASE)
    if explicit and explicit.group(1).isupper() and explicit.group(1) in airports:
        return explicit.group(1).upper()
    for token in re.findall(r"\b[A-Za-z]{3}\b", text):
        if token.isupper() and token in airports:
            return token
    return None


@lru_cache(maxsize=1)
def _airport_index() -> dict[str, Any]:
    return airportsdata.load("IATA")


@lru_cache(maxsize=256)
def _airport_coordinates(code: str | None) -> tuple[float, float] | None:
    if not code:
        return None
    airport = _airport_index().get(code.upper())
    if not isinstance(airport, Mapping):
        return None
    latitude, longitude = airport.get("lat"), airport.get("lon")
    if not isinstance(latitude, (int, float)) or not isinstance(longitude, (int, float)):
        return None
    return float(latitude), float(longitude)


def _trip_destination(trip: Mapping[str, object]) -> str | None:
    raw_items = trip.get("items")
    items = (
        [item for item in raw_items if isinstance(item, Mapping)]
        if isinstance(raw_items, list)
        else []
    )
    _, destination = _trip_route(trip, items)
    return destination.upper() if destination else None


def _trip_arrival_date(trip: Mapping[str, object], destination: str | None) -> date | None:
    items = trip.get("items")
    if isinstance(items, list):
        arrivals = [
            local_airport_datetime(end, destination).date()
            for item in items
            if isinstance(item, Mapping) and _item_route_values(item)[1] == destination
            for end in [_as_datetime(item.get("ends_at"))]
            if end is not None
        ]
        if arrivals:
            return min(arrivals)
    details = trip.get("trip")
    return _as_date(details.get("starts_on")) if isinstance(details, Mapping) else None


def _item_departure_date(item: Mapping[str, object]) -> date | None:
    metadata = _item_metadata(item)
    value = metadata.get("departure_date")
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    starts_at = _as_datetime(item.get("starts_at"))
    return starts_at.date() if starts_at is not None else None


def _weather_card(location: str, forecast: WeatherForecast) -> str:
    lines = [f"🌦️ Weather for {location}", forecast.summary]
    if forecast.temperature_c is not None:
        lines.append(f"Temperature: {forecast.temperature_c:.0f}°C")
    if forecast.precipitation_probability is not None:
        lines.append(f"Rain chance: {forecast.precipitation_probability:.0%}")
    return "\n".join(lines) + f"\nSource: {forecast.source}"


def _weather_location(text: str) -> str | None:
    match = re.search(
        r"(?:weather|forecast|rain|temperature)\s+(?:in|for|at|near)\s+(.+?)"
        r"(?:\s+(?:today|tomorrow|on\s+\d{4}-\d{2}-\d{2}))?[?!.,]*$",
        text.strip(),
        re.IGNORECASE,
    )
    if match:
        location = re.sub(r"\s+", " ", match.group(1)).strip(" ,.?!")
        return location or None
    return _airport_code(text)


def _weather_date(text: str) -> date | None:
    lowered = text.casefold()
    if "tomorrow" in lowered:
        return date.today() + timedelta(days=1)
    if "today" in lowered:
        return date.today()
    match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if match:
        try:
            return date.fromisoformat(match.group(1))
        except ValueError:
            return None
    return None


def _attachment_batch_key(envelope: IncomingEnvelope) -> str:
    thread = envelope.external_thread_id or envelope.sender
    return f"{envelope.tenant_id}:{envelope.user_id}:{thread}"


def _trip_reply(trip: Mapping[str, object]) -> str | None:
    raw_items = trip.get("items")
    if not isinstance(raw_items, list):
        return None
    items = [
        item
        for item in raw_items
        if isinstance(item, Mapping) and str(item.get("kind") or "") == "flight"
    ]
    if not items:
        return None
    items.sort(key=_item_sort_key)

    origin, destination = _trip_route(trip, items)
    lines = ["✈️ *Reconstructed trip*"]
    if origin and destination:
        returning = _item_route_values(items[-1])[1] == origin
        lines.append(f"{origin} → {destination}" + (f" → {origin}" if returning else ""))
    date_window = _date_window(trip.get("trip"))
    if date_window:
        lines.append(date_window)
    lines.extend(["", "*Flight legs*"])
    missing: list[str] = []
    inferred: list[str] = []
    for index, item in enumerate(items, start=1):
        departure, _ = _item_route_values(item)
        if index == 1:
            lines.extend(["", "*Outbound*"])
        elif departure == destination:
            lines.extend(["", "*Return*"])
        label = _item_label(item)
        route = _item_route(item)
        line = f"*{index}. {label}*"
        if route:
            line += f"  {route}"
        timing = _item_timing(item)
        line += f"\n{timing or 'departure time not read'}"
        if index > 1:
            lines.append("")
        lines.append(line)
        missing.extend(_missing_fields(item, label))
        metadata = _item_metadata(item)
        if metadata.get("date_inferred"):
            reason = _text(metadata.get("date_inference_reason")) or "a connecting flight"
            inferred.append(f"{label} date from {reason}")

    connections = _connections(items)
    if connections:
        lines.extend(["", f"Connections: {' · '.join(connections)}"])
    if inferred:
        lines.extend(["", f"Inferred from connections: {'; '.join(inferred)}"])
    travelers = trip.get("travelers")
    names = (
        [
            str(item.get("display_name"))
            for item in travelers
            if isinstance(item, Mapping) and item.get("display_name")
        ]
        if isinstance(travelers, list)
        else []
    )
    if names:
        lines.extend(["", f"Travelers: {', '.join(names)}"])
    if missing:
        lines.extend(["", f"Still to verify: {'; '.join(dict.fromkeys(missing))}"])
    else:
        lines.extend(["", "All visible flight details are captured."])
    lines.extend(
        [
            "",
            "Ask: “when is my flight?” · “weather when I go” · “flight status”",
        ]
    )
    return "\n".join(lines)


def _flight_card(flights: list[ReservationExtraction], *, assignment_pending: bool = False) -> str:
    lines = ["✈️ Reconstructed trip so far", "", "Flight legs"]
    missing: list[str] = []
    for index, flight in enumerate(flights, start=1):
        label = flight.external_id or flight.title or "flight"
        route = " → ".join(
            value for value in (flight.departure_airport, flight.arrival_airport) if value
        )
        line = f"{index}. {label}"
        if route:
            line += f"  {route}"
        line += f" — {_item_timing(flight) or 'departure time not read'}"
        lines.append(line)
        missing.extend(_missing_fields(flight, label))
    if missing:
        lines.extend(["", f"Still to verify: {'; '.join(dict.fromkeys(missing))}"])
    lines.extend(
        [
            "",
            (
                "These flight details are not assigned yet. Choose a trip below before I add them."
                if assignment_pending
                else (
                    "Send “confirm” when it looks right, or send a clearer screenshot "
                    "for a flagged field."
                )
            ),
        ]
    )
    return "\n".join(lines)


def _item_sort_key(item: Mapping[str, object]) -> tuple[bool, str]:
    value = _as_datetime(item.get("starts_at"))
    return (value is None, value.isoformat() if value is not None else str(item.get("title") or ""))


def _trip_route(
    trip: Mapping[str, object], items: list[Mapping[str, object]]
) -> tuple[str | None, str | None]:
    journey_origin: str | None = None
    journey_destination: str | None = None
    departures: list[str] = []
    arrivals: list[str] = []
    for item in items:
        metadata = _item_metadata(item)
        journey_origin = journey_origin or _text(metadata.get("journey_origin_airport"))
        journey_destination = journey_destination or _text(
            metadata.get("journey_destination_airport")
        )
        departure, arrival = _item_route_values(item)
        if departure:
            departures.append(departure)
        if arrival:
            arrivals.append(arrival)
    trip_data = trip.get("trip")
    trip_destination = (
        _text(trip_data.get("destination")) if isinstance(trip_data, Mapping) else None
    )
    origin = journey_origin or (departures[0] if departures else None)
    destination = journey_destination
    if destination == origin:
        destination = next((arrival for arrival in arrivals if arrival != origin), None)
    return (
        origin,
        destination or trip_destination or (arrivals[-1] if arrivals else None),
    )


def _date_window(value: object) -> str | None:
    if not isinstance(value, Mapping):
        return None
    starts = _as_date(value.get("starts_on"))
    ends = _as_date(value.get("ends_on"))
    if starts is None:
        return None
    if ends is None or ends == starts:
        return f"{starts:%b} {starts.day}, {starts.year}"
    if starts.year == ends.year and starts.month == ends.month:
        return f"{starts:%b} {starts.day}–{ends.day}, {starts.year}"
    return f"{starts:%b} {starts.day}–{ends:%b} {ends.day}, {ends.year}"


def _item_label(item: Mapping[str, object]) -> str:
    return _text(item.get("external_id")) or _text(item.get("title")) or "flight"


def _item_route(item: Mapping[str, object]) -> str:
    departure, arrival = _item_route_values(item)
    return " → ".join(value for value in (departure, arrival) if value)


def _item_route_values(
    item: Mapping[str, object] | ReservationExtraction,
) -> tuple[str | None, str | None]:
    metadata = _item_metadata(item)
    departure = (
        _text(_item_value(item, "departure_airport"))
        or _text(metadata.get("departure_airport"))
        or _text(_item_value(item, "location"))
    )
    arrival = _text(_item_value(item, "arrival_airport")) or _text(metadata.get("arrival_airport"))
    return departure, arrival


def _item_timing(item: Mapping[str, object] | ReservationExtraction) -> str | None:
    departure, arrival = _item_route_values(item)
    metadata = _item_metadata(item)
    starts = _as_datetime(_item_value(item, "starts_at"))
    ends = _as_datetime(_item_value(item, "ends_at"))
    departure_clock = _text(
        _item_value(item, "departure_time_local") or metadata.get("departure_time_local")
    )
    arrival_clock = _text(
        _item_value(item, "arrival_time_local") or metadata.get("arrival_time_local")
    )
    if starts is None and not departure_clock and not arrival_clock:
        return None
    if starts is None:
        return " → ".join(value for value in (departure_clock, arrival_clock) if value)
    local_start = local_airport_datetime(starts, departure)
    start_clock = local_start.strftime("%I:%M %p").lstrip("0")
    timing = f"{local_start:%a, %b} {local_start.day} at {start_clock}"
    if local_start.tzname():
        timing += f" {local_start.tzname()}"
    if ends is not None:
        local_end = local_airport_datetime(ends, arrival)
        end_clock = f"{local_end.strftime('%I:%M %p').lstrip('0')}"
        if local_end.date() != local_start.date():
            end_clock = f"{local_end:%a, %b} {local_end.day} at {end_clock}"
        if local_end.tzname():
            end_clock += f" {local_end.tzname()}"
        timing += f" → {end_clock}"
    elif arrival_clock:
        timing += f" → {arrival_clock}"
    return timing


def _missing_fields(item: Mapping[str, object] | ReservationExtraction, label: str) -> list[str]:
    missing: list[str] = []
    departure, arrival = _item_route_values(item)
    if not departure or not arrival:
        missing.append(f"{label} route")
    metadata = _item_metadata(item)
    has_departure_time = bool(
        _item_value(item, "starts_at")
        or _item_value(item, "departure_time_local")
        or metadata.get("departure_time_local")
    )
    has_arrival_time = bool(
        _item_value(item, "ends_at")
        or _item_value(item, "arrival_time_local")
        or metadata.get("arrival_time_local")
    )
    has_date = bool(
        _item_value(item, "starts_at")
        or _item_value(item, "departure_date")
        or metadata.get("departure_date")
    )
    if not has_date:
        missing.append(f"{label} date")
    if not has_departure_time:
        missing.append(f"{label} departure time")
    if not has_arrival_time:
        missing.append(f"{label} arrival time")
    return missing


def _connections(items: list[Mapping[str, object]]) -> list[str]:
    result: list[str] = []
    for index, (previous, current) in enumerate(zip(items, items[1:], strict=False), start=1):
        end = _as_datetime(previous.get("ends_at"))
        start = _as_datetime(current.get("starts_at"))
        if end is None or start is None:
            continue
        minutes = int((start - end).total_seconds() // 60)
        if 0 <= minutes <= 24 * 60:
            result.append(f"{index}→{index + 1}: {minutes // 60}h {minutes % 60:02d}m")
    return result


def _item_metadata(item: Mapping[str, object] | ReservationExtraction) -> Mapping[str, object]:
    value = _item_value(item, "metadata")
    return value if isinstance(value, Mapping) else {}


def _item_value(item: Mapping[str, object] | ReservationExtraction, name: str) -> object:
    return item.get(name) if isinstance(item, Mapping) else getattr(item, name, None)


def _text(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _as_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _as_date(value: object) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _message_input(
    envelope: IncomingEnvelope,
    row: Any,
    *,
    thread_id: str,
    payload: Mapping[str, object] | None = None,
) -> dict[str, object]:
    metadata = dict(envelope.metadata)
    embedded = metadata.pop("payload", None)
    values: dict[str, object] = {}
    if isinstance(embedded, Mapping):
        values.update(embedded)
    values.update(metadata)
    if payload is not None:
        values.update(payload)
    values.setdefault("sender", envelope.sender)
    values.setdefault("recipient", envelope.sender)
    values["channel"] = envelope.channel.value
    values.setdefault("channel_adapter", envelope.provider)
    values["thread_id"] = thread_id
    return {
        "request_id": str(metadata.get("request_id") or envelope.external_message_id),
        "tenant_id": str(envelope.tenant_id),
        "user_id": str(envelope.user_id) if envelope.user_id else "",
        "conversation_id": str(getattr(row, "conversation_id", "") or ""),
        "trip_id": str(metadata.get("trip_id") or values.get("trip_id") or ""),
        "message_id": str(getattr(row, "id", envelope.envelope_id)),
        "entrypoint": "message",
        "request_text": envelope.text,
        "text": envelope.text,
        "payload": values,
    }


def _event_input(
    event: ExternalEvent,
    row: Any,
    *,
    thread_id: str,
) -> dict[str, object]:
    values = dict(event.payload)
    values["thread_id"] = thread_id
    return {
        "request_id": str(values.get("request_id") or event.external_event_id),
        "tenant_id": str(event.tenant_id),
        "user_id": str(event.user_id) if event.user_id else "",
        "trip_id": str(event.trip_id) if event.trip_id else str(values.get("trip_id") or ""),
        "event_id": str(getattr(row, "id", event.id)),
        "external_event_id": event.external_event_id,
        "entrypoint": "event",
        "event_type": event.event_type,
        "payload": values,
    }


def _duplicate_result(
    kind: str,
    row: Any,
    thread_id: str,
    **extra: object,
) -> dict[str, object]:
    identifier = getattr(row, "id", None)
    result: dict[str, object] = {
        "status": "duplicate",
        "duplicate": True,
        "record_type": kind,
        "record_id": str(identifier) if identifier is not None else None,
        "thread_id": thread_id,
    }
    result.update(extra)
    return result


def _with_identity(result: Any, **values: object) -> Mapping[str, object]:
    if isinstance(result, Mapping):
        output = {
            key: result[key]
            for key in ("status", "response_text", "approval_id", "approval_ids", "error_code")
            if key in result
        }
    else:
        output = {"result": result}
    for key, value in values.items():
        output.setdefault(key, str(value) if isinstance(value, UUID) else value)
    return output


__all__ = [
    "ApplicationCoordinator",
    "Runtime",
    "RuntimeFacade",
    "build_graph_dependencies",
    "build_runtime",
    "create_graph_dependencies",
    "create_runtime",
]
