"""Trip-scoped editor API. Never accepts user/tenant ownership headers."""

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import select

from vayca_agent.api.dependencies import get_container
from vayca_agent.api.schemas import TripCopyRequest
from vayca_agent.db.models import (
    ChannelIdentity,
    Conversation,
    DomainEvent,
    MonitoringSubscription,
    PlaceRecord,
    ShareGrant,
    TripAccess,
    TripAccessSession,
    TripItem,
    User,
)
from vayca_agent.db.repositories import NotFoundError, TenantScopeError
from vayca_agent.domain.enums import Channel, TripStatus
from vayca_agent.domain.messages import MessageAttachment
from vayca_agent.domain.providers import FlightObservation
from vayca_agent.recommendation import FailureAttributionError, RecommendationMode
from vayca_agent.recommendation.geography import in_destination_or_day_trip, split_destination_names
from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.itinerary_drafts import (
    DraftDayApproval,
    evolve_draft,
    get_or_freeze_draft,
    store_draft,
)
from vayca_agent.services.itinerary_drafts import (
    approve_day as approve_draft_day,
)
from vayca_agent.services.itinerary_replanning import (
    ReplanAccept,
    ReplanInput,
    apply_replan,
    create_replan_proposal,
    fetch_replan_weather,
)
from vayca_agent.services.plans import (
    PlanConflict,
    PlanCreate,
    PlanEdit,
    PlanReorder,
    PlanUndo,
    agenda,
    duplicate_review,
    hide_duplicate_items,
    itinerary_scope,
    owned_trip,
    reorder_plans,
    save_plan,
    undo_plans,
    validate_operation_binding,
)
from vayca_agent.services.recommendations import RecommendationRequest
from vayca_agent.services.recommendations import recommend as recommend_places
from vayca_agent.services.sightseeing import build_day_draft

router = APIRouter(prefix="/itinerary", tags=["itinerary"])
ASSETS = Path(__file__).parents[1] / "static" / "itinerary"


class ShareLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expires_in_seconds: int | None = Field(default=None, ge=1, le=90 * 24 * 60 * 60)
    audience: Literal["link", "person", "group"] = "link"
    recipient_user_id: UUID | None = None
    access_mode: Literal["view", "edit"] = "view"
    allow_save: bool = False
    allow_copy: bool = False


class PreserveLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rotate: bool = False


class DuplicateCleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_ids: list[UUID] = Field(min_length=1, max_length=100)
    expected_revision: datetime
    request_id: UUID


class TripMemoryItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: UUID
    action: Literal["visited", "loved", "skipped"] | None = None


class TripMemoryCaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: AwareDatetime
    items: list[TripMemoryItemRequest] = Field(default_factory=list, max_length=100)
    share_with_friends: bool = False
    pace_decision: Literal["relaxed", "balanced", "packed", "skip"] | None = None


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=5, max_length=300)
    request_id: UUID
    target_item_id: UUID | None = None


HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; "
        "connect-src 'self'; frame-src https://www.google.com; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
}


def _draft_options(suggestions, destination):
    preferences = suggestions.get("itinerary", {}).get("preferences", {})
    destinations = (
        preferences.get("destination_legs") or split_destination_names(destination) or [destination]
    )
    return [
        option
        for option in suggestions["options"]
        if any(
            in_destination_or_day_trip(
                option,
                leg,
                allow_day_trips=preferences.get("day_trip_preference") == "include_day_trips",
            )
            for leg in destinations
        )
    ]


async def _draft_conversation(repo, scope, token, *, lock=False):
    """Resolve the owner's conversation for owner grants and shared sessions alike."""

    tenant_id, user_id, trip_id = scope
    if "." in token:
        try:
            conversation_id = UUID(token.split(".", 1)[0])
        except ValueError as exc:
            raise TenantScopeError("conversation is not in itinerary scope") from exc
        statement = select(Conversation).where(
            Conversation.tenant_id == tenant_id,
            Conversation.owner_user_id == user_id,
            Conversation.id == conversation_id,
        )
        if lock:
            statement = statement.with_for_update()
        return await repo.session.scalar(statement)

    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None:
        raise TenantScopeError("trip is not in itinerary scope")
    candidates = await repo.list_conversations(
        tenant_id,
        owner_user_id=trip.owner_user_id,
        limit=100,
    )
    for candidate in candidates:
        metadata = candidate.metadata_json or {}
        drafts = metadata.get("itinerary_drafts")
        recent = metadata.get("recommendation_options")
        question_results = metadata.get("itinerary_ask_results")
        legacy_question = metadata.get("itinerary_question")
        if str(trip_id) not in (drafts if isinstance(drafts, Mapping) else {}):
            has_recent = isinstance(recent, Mapping) and recent.get("trip_id") == str(trip_id)
            trip_questions = (
                question_results.get(str(trip_id))
                if isinstance(question_results, Mapping)
                else None
            )
            has_question = isinstance(trip_questions, Mapping) and bool(trip_questions)
            has_legacy_question = isinstance(legacy_question, Mapping) and legacy_question.get(
                "trip_id"
            ) == str(trip_id)
            if not (has_recent or has_question or has_legacy_question):
                continue
        if not lock:
            return candidate
        return await repo.session.scalar(
            select(Conversation)
            .where(
                Conversation.tenant_id == tenant_id,
                Conversation.owner_user_id == trip.owner_user_id,
                Conversation.id == candidate.id,
            )
            .with_for_update()
        )
    return None


def _recent_recommendations(conversation, trip_id):
    if conversation is None:
        return None
    recent = (conversation.metadata_json or {}).get("recommendation_options")
    if not isinstance(recent, Mapping) or recent.get("trip_id") != str(trip_id):
        return None
    try:
        expires_at = datetime.fromisoformat(recent["expires_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return dict(recent) if expires_at > datetime.now(UTC) else None


def _question_result(conversation, trip_id, user_id):
    if conversation is None:
        return None
    results = (conversation.metadata_json or {}).get("itinerary_ask_results")
    trip_results = results.get(str(trip_id)) if isinstance(results, Mapping) else None
    question = trip_results.get(str(user_id)) if isinstance(trip_results, Mapping) else None
    if (
        not isinstance(question, Mapping)
        or question.get("trip_id") != str(trip_id)
        or question.get("user_id") != str(user_id)
    ):
        return None
    return dict(question)


def _flight_identifier(value: object) -> str:
    return "".join(character for character in str(value or "").upper() if character.isalnum())


def _public_share_projection(result: dict[str, Any]) -> None:
    public_fields = {
        "title",
        "kind",
        "status",
        "starts_local",
        "starts_at",
        "ends_local",
        "ends_at",
        "arrival_timezone_label",
        "timezone",
        "timezone_label",
        "duration_minutes",
        "travel_minutes",
        "travel_mode",
        "location",
        "plan_order",
        "editable",
    }
    result["items"] = [
        {
            **{key: item[key] for key in public_fields if key in item},
            "id": f"shared-stop-{index + 1}",
            "editable": False,
        }
        for index, item in enumerate(result["items"])
    ]
    trip = result["trip"]
    trip["id"] = "shared"
    public_revision = {
        "trip": {key: value for key, value in trip.items() if key != "revision"},
        "items": result["items"],
        "warnings": result.get("warnings", []),
    }
    trip["revision"] = (
        "public:"
        + sha256(
            json.dumps(public_revision, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
    )


async def _trip_flight_changes(repo, tenant_id: UUID, user_id: UUID, trip_id: UUID):
    items = {
        item.id: item
        for item in await repo.list_trip_items(tenant_id, trip_id)
        if item.kind.value == "flight"
    }
    if not items:
        return []
    subscriptions = (
        await repo.session.scalars(
            select(MonitoringSubscription)
            .where(
                MonitoringSubscription.tenant_id == tenant_id,
                MonitoringSubscription.trip_id == trip_id,
                MonitoringSubscription.user_id == user_id,
                MonitoringSubscription.status == "active",
            )
            .order_by(MonitoringSubscription.created_at)
        )
    ).all()
    changes = []
    for subscription in subscriptions:
        metadata = subscription.metadata_json or {}
        try:
            item_id = UUID(str(metadata.get("trip_item_id")))
            item = items[item_id]
            observation = FlightObservation.model_validate(subscription.last_state_payload or {})
        except (KeyError, TypeError, ValueError):
            continue
        requested_flight, _, subject_date = subscription.subject.partition("#")
        if (
            _flight_identifier(requested_flight) != _flight_identifier(item.external_id)
            or _flight_identifier(observation.flight_number) != _flight_identifier(requested_flight)
            or item.starts_at is None
        ):
            continue
        try:
            from vayca_agent.services.reservation_extractor import local_airport_date

            origin = (item.metadata_json or {}).get("departure_airport")
            departure_date = date.fromisoformat(str(metadata.get("departure_date") or subject_date))
            item_date = local_airport_date(item.starts_at, origin)
            observed_departure = observation.scheduled_departure_at or observation.departure_at
            observed_date = (
                local_airport_date(observed_departure, origin)
                if observed_departure is not None
                else None
            )
        except (TypeError, ValueError):
            continue
        if departure_date != item_date or observed_date != departure_date:
            continue
        status = observation.status.strip().casefold()
        if observation.cancelled or status in {"cancelled", "canceled"}:
            change_type = "cancelled"
        elif observation.diverted or status == "diverted":
            change_type = "diverted"
        elif (observation.delay_minutes or 0) >= 15 or status == "delayed":
            change_type = "delayed"
        else:
            continue
        observed_at = subscription.last_state_observed_at or observation.observed_at
        changes.append(
            {
                "item_id": str(item_id),
                "flight_number": observation.flight_number,
                "status": change_type,
                "delay_minutes": observation.delay_minutes,
                "last_observed_at": observed_at.isoformat(),
            }
        )
    return changes


async def _trip_card_photo_event(repo, tenant_id: UUID, user_id: UUID, trip_id: UUID):
    return await repo.session.scalar(
        select(DomainEvent)
        .where(
            DomainEvent.tenant_id == tenant_id,
            DomainEvent.aggregate_type == "trip",
            DomainEvent.aggregate_id == trip_id,
            DomainEvent.actor_user_id == user_id,
            DomainEvent.event_type == "trip.card_photo_selected",
        )
        .order_by(DomainEvent.created_at.desc())
        .limit(1)
    )


def _recent_question(conversation, trip_id, user_id):
    question = _question_result(conversation, trip_id, user_id)
    if question is None:
        return None
    try:
        expires_at = datetime.fromisoformat(question["expires_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return question if expires_at.tzinfo and expires_at > datetime.now(UTC) else None


@router.get("", include_in_schema=False)
async def editor():
    return FileResponse(ASSETS / "index.html", headers=HEADERS)


@router.get("/assets/{name}", include_in_schema=False)
async def asset(name: str):
    if name not in {"editor.js", "style.css"}:
        raise HTTPException(404)
    return FileResponse(ASSETS / name, headers=HEADERS)


@router.get("/sw.js", include_in_schema=False)
async def service_worker():
    return FileResponse(ASSETS / "sw.js", headers={**HEADERS, "Cache-Control": "no-cache"})


async def access(request: Request, active=Depends(get_container)):
    token = request.headers.get("authorization", "")
    if not token.startswith("Bearer ") or len(token) > 150:
        raise HTTPException(401, "Open a fresh itinerary link from WhatsApp.", headers=HEADERS)
    coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
    presented = token[7:]
    try:
        async with coordinator._unit_of_work() as uow:
            if presented.startswith("share:"):
                from vayca_agent.services.social import resolve_public_view_share

                scope = (
                    await resolve_public_view_share(
                        uow.repository, presented.removeprefix("share:")
                    )
                )["scope"]
            else:
                scope = (await itinerary_scope(uow.repository, presented))["scope"]
    except TenantScopeError as exc:
        raise HTTPException(
            401,
            "This link expired or was revoked. Ask VAYCA for a fresh itinerary link.",
            headers=HEADERS,
        ) from exc
    return coordinator, scope, presented


@router.get("/api")
async def get_agenda(auth=Depends(access)):
    coordinator, scope, token = auth
    async with coordinator._unit_of_work() as uow:
        if token.startswith("share:"):
            from vayca_agent.services.social import resolve_public_view_share

            scope = (await resolve_public_view_share(uow.repository, token.removeprefix("share:")))[
                "scope"
            ]
            result = await agenda(uow.repository, *scope)
            # The configured Places key is intentionally browser-visible for Maps Embed.
            result["maps_embed_key"] = getattr(coordinator, "google_maps_embed_api_key", None)
            # A public share is intentionally a saved-itinerary view only. Do not read
            # the owner's conversation drafts or expose an edit capability.
            result["trip"].update(
                {
                    "access_mode": "view",
                    "can_share": False,
                    "can_complete": False,
                    "can_save": False,
                    "can_copy": False,
                    "memory_captured": False,
                    "memory_candidates": [],
                    "memory_photo_available": False,
                    "flight_changes": [],
                    "actor_user_id": None,
                    "access_id": None,
                }
            )
            for item in result["items"]:
                item["editable"] = False
            result["recommendations"] = None
            result["replan_proposal"] = None
            result["last_replan_change"] = None
            result["duplicate_review"] = None
            result["last_synced_at"] = datetime.now(UTC).isoformat()
            result["sync_age_seconds"] = 0
            _public_share_projection(result)
            return JSONResponse(result, headers=HEADERS)
        decision = await itinerary_scope(uow.repository, token)
        scope = decision["scope"]
        result = await agenda(uow.repository, *scope)
        from vayca_agent.services.social import friend_visit_counts

        item_ids = set()
        for item in result["items"]:
            if item.get("status") != "planned" or item.get("kind") == "flight":
                continue
            try:
                item_ids.add(UUID(str(item["id"])))
            except (ValueError, TypeError):
                continue
        item_place_ids = {}
        if item_ids:
            rows = (
                await uow.repository.session.scalars(
                    select(TripItem).where(
                        TripItem.tenant_id == scope[0],
                        TripItem.trip_id == scope[2],
                        TripItem.id.in_(item_ids),
                    )
                )
            ).all()
            for row in rows:
                metadata = row.metadata_json or {}
                try:
                    item_place_ids[str(row.id)] = UUID(
                        str(metadata.get("canonical_place_id") or metadata.get("place_id"))
                    )
                except (ValueError, TypeError):
                    continue
        visit_counts = await friend_visit_counts(
            uow.repository, scope[0], scope[1], set(item_place_ids.values())
        )
        for item in result["items"]:
            count = visit_counts.get(item_place_ids.get(item["id"]))
            if count:
                item["friend_visit_count"] = count
        result["trip"]["access_mode"] = decision["mode"]
        result["trip"]["can_share"] = decision["mode"] == "owner"
        shared_access = (
            await uow.repository.session.get(TripAccess, decision["access_id"])
            if decision["access_id"]
            else None
        )
        permissions = (
            shared_access.permission_set
            if shared_access
            and shared_access.tenant_id == scope[0]
            and shared_access.trip_id == scope[2]
            and shared_access.user_id == scope[1]
            and shared_access.revoked_at is None
            else {}
        )
        result["trip"]["can_save"] = bool(permissions.get("save"))
        result["trip"]["can_copy"] = bool(permissions.get("copy"))
        result["trip"]["can_complete"] = decision["mode"] == "owner"
        result["trip"]["memory_captured"] = False
        result["trip"]["memory_photo_available"] = False
        result["trip"]["flight_changes"] = (
            await _trip_flight_changes(uow.repository, *scope)
            if decision["mode"] == "owner"
            else []
        )
        if decision["mode"] == "owner":
            photo_event = await _trip_card_photo_event(uow.repository, *scope)
            if photo_event is not None:
                try:
                    UUID(str((photo_event.payload or {}).get("source_attachment_id")))
                    result["trip"]["memory_photo_available"] = True
                except (ValueError, TypeError):
                    pass
        result["trip"]["memory_candidates"] = []
        result["trip"]["memory_summary"] = []
        result["trip"]["memory_unmatched_count"] = 0
        result["trip"]["memory_pace_decision"] = None
        if decision["mode"] == "owner" and result["trip"]["status"] == TripStatus.COMPLETED.value:
            from vayca_agent.places.user_input import itinerary_memory_candidates

            marker = f"trip-memory-captured:{scope[1]}:{scope[2]}"
            capture_event = await uow.repository.session.scalar(
                select(DomainEvent).where(
                    DomainEvent.tenant_id == scope[0],
                    DomainEvent.idempotency_key == marker,
                )
            )
            result["trip"]["memory_captured"] = capture_event is not None
            if capture_event is not None:
                result["trip"]["memory_pace_decision"] = (capture_event.payload or {}).get(
                    "pace_decision"
                )
            if not result["trip"]["memory_captured"]:
                result["trip"]["memory_candidates"] = await itinerary_memory_candidates(
                    uow.repository, *scope
                )
                now = datetime.now(UTC)
                possible_memories = sum(
                    item["kind"] != "flight"
                    and item["status"] not in {"cancelled", "idea"}
                    and item["starts_at"]
                    and datetime.fromisoformat(item["starts_at"]) <= now
                    for item in result["items"]
                )
                result["trip"]["memory_unmatched_count"] = max(
                    0, possible_memories - len(result["trip"]["memory_candidates"])
                )
            else:
                events = (
                    await uow.repository.session.execute(
                        select(DomainEvent, PlaceRecord)
                        .join(
                            PlaceRecord,
                            (PlaceRecord.tenant_id == DomainEvent.tenant_id)
                            & (PlaceRecord.id == DomainEvent.aggregate_id),
                        )
                        .where(
                            DomainEvent.tenant_id == scope[0],
                            DomainEvent.actor_user_id == scope[1],
                            DomainEvent.event_type == "places.interaction",
                            DomainEvent.aggregate_type == "place",
                            DomainEvent.payload["trip_id"].as_string() == str(scope[2]),
                        )
                        .order_by(DomainEvent.created_at)
                    )
                ).all()
                item_order = {item["id"]: index for index, item in enumerate(result["items"])}
                for event, place in events:
                    payload = event.payload or {}
                    context = payload.get("context") or {}
                    item_id = str(context.get("trip_item_id") or "")
                    action = payload.get("event_type")
                    if (
                        context.get("source") != "post_trip_feedback"
                        or not item_id
                        or action not in {"visited", "liked", "skipped"}
                    ):
                        continue
                    location = place.address or ", ".join(
                        value for value in (place.city, place.region, place.country) if value
                    )
                    result["trip"]["memory_summary"].append(
                        {
                            "item_id": item_id,
                            "title": place.canonical_name,
                            "location": location,
                            "action": "loved" if action == "liked" else action,
                            "shared": payload.get("visibility") == "friends"
                            and action == "visited",
                        }
                    )
                result["trip"]["memory_summary"].sort(
                    key=lambda item: item_order.get(item["item_id"], len(item_order))
                )
        if decision["mode"] == "view":
            for item in result["items"]:
                item["editable"] = False
        result["duplicate_review"] = (
            duplicate_review(
                await uow.repository.list_trip_items(scope[0], scope[2]),
                result["trip"]["timezone"],
            )
            if decision["mode"] == "owner"
            else None
        )
        # The configured Places key is intentionally browser-visible for Maps Embed.
        result["maps_embed_key"] = getattr(coordinator, "google_maps_embed_api_key", None)
        if decision["mode"] == "view":
            result["recommendations"] = None
            result["replan_proposal"] = None
            result["last_replan_change"] = None
            result["question_options"] = None
        else:
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            metadata = conversation.metadata_json if conversation else {}
            drafts = metadata.get("itinerary_drafts") if isinstance(metadata, Mapping) else {}
            has_stored = isinstance(drafts, Mapping) and str(scope[2]) in drafts
            recent = _recent_recommendations(conversation, scope[2])
            if has_stored:
                result["recommendations"] = await get_or_freeze_draft(
                    uow.repository,
                    conversation,
                    tenant_id=scope[0],
                    actor_user_id=scope[1],
                    trip_id=scope[2],
                )
            elif recent and recent.get("itinerary"):
                result["recommendations"] = await get_or_freeze_draft(
                    uow.repository,
                    conversation,
                    tenant_id=scope[0],
                    actor_user_id=scope[1],
                    trip_id=scope[2],
                    fallback=recent,
                )
            else:
                result["recommendations"] = recent
            proposal = metadata.get("replan_proposal") if isinstance(metadata, Mapping) else None
            result["replan_proposal"] = (
                proposal
                if isinstance(proposal, Mapping) and proposal.get("status") == "proposed"
                else None
            )
            result["last_replan_change"] = (
                metadata.get("last_replan_change") if isinstance(metadata, Mapping) else None
            )
            recent_question = _recent_question(conversation, scope[2], scope[1])
            result["question_options"] = (
                recent_question
                if recent_question
                and recent_question.get("input_revision") == result["trip"].get("revision")
                else None
            )
        result["last_synced_at"] = datetime.now(UTC).isoformat()
        result["sync_age_seconds"] = 0
    return JSONResponse(result, headers=HEADERS)


def _current_or_next_stop(view: Mapping[str, Any], now: datetime) -> Mapping[str, Any] | None:
    trip = view.get("trip") if isinstance(view.get("trip"), Mapping) else {}
    default_zone = str(trip.get("timezone") or "UTC")
    current = []
    upcoming = []
    scheduled: dict[datetime, list[tuple[datetime | None, Mapping[str, Any]]]] = {}
    for item in view.get("items") or []:
        if not isinstance(item, Mapping) or item.get("kind") == "flight":
            continue
        if item.get("status") in {"cancelled", "completed", "idea"}:
            continue
        try:
            starts_at = datetime.fromisoformat(str(item.get("starts_at")))
            if starts_at.tzinfo is None or starts_at.utcoffset() is None:
                continue
            try:
                zone = ZoneInfo(str(item.get("timezone") or default_zone))
            except ZoneInfoNotFoundError:
                zone = ZoneInfo("UTC")
        except (TypeError, ValueError):
            continue
        ends_at = None
        if item.get("ends_at"):
            try:
                ends_at = datetime.fromisoformat(str(item["ends_at"]))
                if ends_at.tzinfo is None or ends_at.utcoffset() is None:
                    continue
            except ValueError:
                continue
        same_local_day = starts_at.astimezone(zone).date() == now.astimezone(zone).date()
        ongoing_from_previous_day = starts_at <= now and ends_at is not None and now < ends_at
        if not same_local_day and not ongoing_from_previous_day:
            continue
        scheduled.setdefault(starts_at, []).append((ends_at, item))
    starts = sorted(scheduled)
    for index, starts_at in enumerate(starts):
        next_start = starts[index + 1] if index + 1 < len(starts) else None
        for ends_at, item in scheduled[starts_at]:
            if starts_at <= now:
                current_until = ends_at or next_start
                if current_until is None or now < current_until:
                    current.append((starts_at, item))
            else:
                upcoming.append((starts_at, item))
    if current:
        return min(current, key=lambda row: row[0])[1]
    return min(upcoming, key=lambda row: row[0])[1] if upcoming else None


@router.get("/api/live/weather")
async def get_live_weather(auth=Depends(access)):
    coordinator, _, token = auth
    checked_at = datetime.now(UTC)
    unavailable = {"status": "unavailable", "checked_at": checked_at.isoformat()}
    if token.startswith("share:"):
        raise HTTPException(403, "Public itinerary links are view-only.", headers=HEADERS)
    async with coordinator._unit_of_work() as uow:
        try:
            decision = await itinerary_scope(uow.repository, token, required="edit")
        except TenantScopeError as exc:
            raise HTTPException(404, "Itinerary not available", headers=HEADERS) from exc
        if decision["mode"] not in {"owner", "edit"}:
            raise HTTPException(403, "Weather checks need itinerary edit access.", headers=HEADERS)
        view = await agenda(uow.repository, *decision["scope"])
    stop = _current_or_next_stop(view, checked_at)
    if stop is None or view["trip"]["status"] in {
        TripStatus.COMPLETED.value,
        TripStatus.ARCHIVED.value,
    }:
        return JSONResponse(unavailable, headers=HEADERS)
    weather_service = getattr(coordinator, "weather_service", None)
    if weather_service is None:
        return JSONResponse(unavailable, headers=HEADERS)
    starts_at = datetime.fromisoformat(str(stop["starts_at"]))
    forecast_at = max(checked_at, starts_at)
    try:
        stop_zone = ZoneInfo(str(stop.get("timezone") or view["trip"].get("timezone") or "UTC"))
    except ZoneInfoNotFoundError:
        stop_zone = ZoneInfo("UTC")
    try:
        latitude = stop.get("latitude")
        longitude = stop.get("longitude")
        coordinate_forecast = getattr(weather_service.provider, "forecast", None)
        location_forecast = getattr(weather_service.provider, "get_weather", None)
        forecast_is_timed = True
        if latitude is not None and longitude is not None and callable(coordinate_forecast):
            forecast = await weather_service.get_forecast(
                float(latitude), float(longitude), at=forecast_at
            )
        elif callable(location_forecast):
            forecast_is_timed = False
            destination = str(stop.get("location") or view["trip"].get("destination") or "").strip()
            if not destination:
                return JSONResponse(
                    {
                        **unavailable,
                        "stop_title": stop.get("title"),
                        "message": "Add a location or map pin to check local weather.",
                    },
                    headers=HEADERS,
                )
            forecast = await weather_service.get_weather(
                destination, date=forecast_at.astimezone(stop_zone).date(), days=1
            )
        else:
            return JSONResponse(
                {
                    **unavailable,
                    "stop_title": stop.get("title"),
                    "message": (
                        "Add a map pin or use a location-based weather provider to check this stop."
                    ),
                },
                headers=HEADERS,
            )
    except Exception:
        return JSONResponse({**unavailable, "stop_title": stop.get("title")}, headers=HEADERS)
    fetched_at = forecast.fetched_at or checked_at
    age_seconds = (checked_at - fetched_at).total_seconds()
    if age_seconds < -5 * 60:
        return JSONResponse({**unavailable, "stop_title": stop.get("title")}, headers=HEADERS)
    stale = age_seconds > 30 * 60
    return JSONResponse(
        {
            "status": "stale" if stale else "available",
            "checked_at": checked_at.isoformat(),
            "stop_title": stop.get("title"),
            "forecast_for": (
                "today"
                if not forecast_is_timed
                else "now"
                if starts_at <= checked_at
                else stop.get("starts_local")
            ),
            "timezone_label": stop.get("timezone_label"),
            "forecast": {
                "summary": forecast.summary,
                "temperature_c": forecast.temperature_c,
                "precipitation_probability": forecast.precipitation_probability,
                "forecast_at": forecast.forecast_at.isoformat(),
                "fetched_at": fetched_at.isoformat(),
                "source": forecast.source,
            },
        },
        headers=HEADERS,
    )


@router.get("/api/trip/memory-photo")
async def trip_memory_photo(auth=Depends(access)):
    coordinator, scope, token = auth
    if token.startswith("share:"):
        raise HTTPException(404, "Trip photo not available.", headers=HEADERS)
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="view")
            scope = decision["scope"]
            if decision["mode"] != "owner":
                raise TenantScopeError("Trip photo is owner-only.")
            trip = await owned_trip(uow.repository, *scope)
            if trip.status != TripStatus.COMPLETED:
                raise ValueError("Complete the trip before viewing its memory photo.")
            event = await _trip_card_photo_event(uow.repository, *scope)
            raw_attachment_id = (event.payload or {}).get("source_attachment_id") if event else None
            attachment_id = UUID(str(raw_attachment_id)) if raw_attachment_id else None
    except (NotFoundError, TenantScopeError) as exc:
        raise HTTPException(404, "Trip photo not available.", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(404, "Trip photo not available.", headers=HEADERS) from exc
    if attachment_id is None:
        raise HTTPException(404, "Trip photo not available.", headers=HEADERS)
    try:
        attachment: MessageAttachment = await coordinator.owned_attachment(
            scope[0], scope[1], attachment_id
        )
        media_type = attachment.content_type.partition(";")[0].strip().casefold()
        if media_type not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
            raise HTTPException(404, "Trip photo not available.", headers=HEADERS)
        providers = getattr(coordinator, "provider_registry", None)
        storage = getattr(providers, "storage", None)
        content = (
            await storage.get(attachment.storage_key)
            if storage and attachment.storage_key
            else None
        )
    except (NotFoundError, TenantScopeError) as exc:
        raise HTTPException(404, "Trip photo not available.", headers=HEADERS) from exc
    if not content:
        raise HTTPException(404, "Trip photo not available.", headers=HEADERS)
    return Response(content, media_type=media_type, headers=HEADERS)


@router.post("/api/trip/complete")
async def complete_browser_trip(auth=Depends(access)):
    coordinator, _, token = auth
    if token.startswith("share:"):
        raise HTTPException(403, "Only the trip owner can complete this trip.", headers=HEADERS)
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            if decision["mode"] != "owner":
                raise TenantScopeError("Only the trip owner can complete this trip.")
            tenant_id, user_id, trip_id = decision["scope"]
            trip = await owned_trip(uow.repository, tenant_id, user_id, trip_id)
            await uow.repository.session.refresh(trip, with_for_update=True)
            if trip.status == TripStatus.ARCHIVED:
                raise ValueError("An archived trip cannot be marked complete.")
            already_completed = trip.status == TripStatus.COMPLETED
            _, inserted = await uow.repository._insert_idempotent(
                DomainEvent,
                {
                    "id": uuid4(),
                    "tenant_id": tenant_id,
                    "actor_user_id": user_id,
                    "aggregate_type": "trip",
                    "aggregate_id": trip_id,
                    "event_type": "TRIP_COMPLETED",
                    "payload": {"source": "owner_confirmed"},
                    "idempotency_key": f"trip:{trip_id}:completed",
                    "processing_status": "completed",
                },
                ("tenant_id", "idempotency_key"),
            )
            if trip.status != TripStatus.COMPLETED:
                trip.status = TripStatus.COMPLETED
            result = {
                "trip_id": trip_id,
                "completed": True,
                "already_completed": already_completed or not inserted,
            }
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    return JSONResponse(jsonable_encoder(result), headers=HEADERS)


@router.post("/api/trip/memories")
async def capture_browser_trip_memories(body: TripMemoryCaptureRequest, auth=Depends(access)):
    coordinator, _, token = auth
    if token.startswith("share:"):
        raise HTTPException(403, "Only the trip owner can save trip memories.", headers=HEADERS)
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            if decision["mode"] != "owner":
                raise TenantScopeError("Only the trip owner can save trip memories.")
            tenant_id, user_id, trip_id = decision["scope"]
            trip = await owned_trip(uow.repository, tenant_id, user_id, trip_id)
            await uow.repository.session.refresh(trip, with_for_update=True)
            if trip.status != TripStatus.COMPLETED:
                raise ValueError("Mark this trip complete before saving memories.")
            selected = [item for item in body.items if item.action]
            if not selected and body.pace_decision is None:
                raise ValueError("Choose a place memory or a pace option to save.")
            if len({item.item_id for item in body.items}) != len(body.items):
                raise ValueError("A trip item can only appear once in the memory form.")
            marker = f"trip-memory-captured:{user_id}:{trip_id}"
            prior = await uow.repository.session.scalar(
                select(DomainEvent).where(
                    DomainEvent.tenant_id == tenant_id,
                    DomainEvent.idempotency_key == marker,
                )
            )
            if prior is not None:
                result = {"trip_id": trip_id, "captured": True, "already_captured": True}
            else:
                current = await agenda(uow.repository, tenant_id, user_id, trip_id, for_update=True)
                if body.expected_revision != datetime.fromisoformat(current["trip"]["revision"]):
                    raise ValueError("The itinerary changed. Refresh before saving memories.")
                from vayca_agent.places.user_input import (
                    InteractionInput,
                    itinerary_place_for_item,
                    record_interaction,
                )

                recorded = 0
                shared_items = 0
                for item in selected:
                    place = await itinerary_place_for_item(
                        uow.repository,
                        tenant_id,
                        user_id,
                        trip_id,
                        item.item_id,
                        for_memory=True,
                    )
                    if place is None:
                        raise ValueError("A selected stop no longer has a verified place match.")
                    event_types = ("liked" if item.action == "loved" else item.action,)
                    share_item = body.share_with_friends and item.action == "visited"
                    shared_items += int(share_item)
                    for event_type in event_types:
                        interaction = InteractionInput(
                            idempotency_key=f"trip:{trip_id}:item:{item.item_id}:{event_type}",
                            place_id=place.id,
                            event_type=event_type,
                            context={
                                "trip_item_id": str(item.item_id),
                                "source": "post_trip_feedback",
                            },
                            share_with_friends=share_item,
                        )
                        await record_interaction(
                            uow.repository,
                            tenant_id,
                            user_id,
                            trip_id,
                            interaction,
                        )
                        recorded += 1
                if body.pace_decision in {"relaxed", "balanced", "packed"}:
                    await uow.repository.set_preference(
                        tenant_id,
                        user_id=user_id,
                        preference_key="travel_pace",
                        value={
                            "text": body.pace_decision,
                            "confirmed": True,
                            "source_trip_id": str(trip_id),
                            "confirmed_at": datetime.now(UTC).isoformat(),
                        },
                        source="user_explicit",
                    )
                await uow.repository._insert_idempotent(
                    DomainEvent,
                    {
                        "id": uuid4(),
                        "tenant_id": tenant_id,
                        "actor_user_id": user_id,
                        "aggregate_type": "trip",
                        "aggregate_id": trip_id,
                        "event_type": "TRIP_MEMORY_CAPTURED",
                        "payload": {
                            "selected_items": len(selected),
                            "interaction_events": recorded,
                            "shared_items": shared_items,
                            "visibility": "friends" if shared_items else "private",
                            "pace_decision": body.pace_decision,
                        },
                        "idempotency_key": marker,
                        "processing_status": "completed",
                    },
                    ("tenant_id", "idempotency_key"),
                )
                result = {
                    "trip_id": trip_id,
                    "captured": True,
                    "already_captured": False,
                    "interaction_events": recorded,
                    "shared_items": shared_items,
                    "pace_decision": body.pace_decision,
                }
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc
    return JSONResponse(jsonable_encoder(result), headers=HEADERS)


@router.post("/api/trip/save")
async def save_shared_trip(auth=Depends(access)):
    coordinator, _, token = auth
    if token.startswith("share:"):
        raise HTTPException(403, "Open a verified shared trip to save it.", headers=HEADERS)
    from vayca_agent.services.social import save_trip

    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token)
            if decision["mode"] == "owner":
                raise TenantScopeError("Only a shared trip can be saved here.")
            result = await save_trip(uow.repository, *decision["scope"])
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    return JSONResponse(jsonable_encoder(result), headers=HEADERS)


@router.post("/api/trip/copy")
async def copy_shared_trip(request: Request, body: TripCopyRequest, auth=Depends(access)):
    coordinator, _, token = auth
    if token.startswith("share:"):
        raise HTTPException(403, "Open a verified shared trip to make a copy.", headers=HEADERS)
    from vayca_agent.services.social import copy_trip, create_access_session

    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token)
            if decision["mode"] == "owner":
                raise TenantScopeError("Only a shared trip can be copied here.")
            tenant_id, user_id, source_trip_id = decision["scope"]
            result = await copy_trip(
                uow.repository,
                tenant_id,
                user_id,
                source_trip_id,
                name=body.name,
                request_id=body.request_id,
                starts_on=body.starts_on,
                ends_on=body.ends_on,
                base_area=body.base_area,
                pace=body.pace,
            )
            if result.get("already_copied"):
                sessions = await uow.repository.session.scalars(
                    select(TripAccessSession)
                    .where(
                        TripAccessSession.tenant_id == tenant_id,
                        TripAccessSession.user_id == user_id,
                        TripAccessSession.trip_id == UUID(str(result["trip_id"])),
                        TripAccessSession.access_mode == "edit",
                        TripAccessSession.revoked_at.is_(None),
                    )
                    .with_for_update()
                )
                for previous_session in sessions:
                    previous_session.revoked_at = datetime.now(UTC)
            session = await create_access_session(
                uow.repository,
                tenant_id,
                user_id,
                result["trip_id"],
                mode="edit",
            )
            result["access_url"] = (
                str(request.base_url).rstrip("/")
                + f"/itinerary?trip={result['trip_id']}#{session['token']}"
            )
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc
    return JSONResponse(jsonable_encoder(result), headers=HEADERS)


@router.post("/api/share")
async def create_browser_share(
    request: Request,
    body: ShareLinkRequest | None = None,
    auth=Depends(access),
):
    coordinator, scope, token = auth
    if token.startswith("share:"):
        raise HTTPException(
            403, "A shared itinerary cannot create another share link.", headers=HEADERS
        )
    from vayca_agent.services.social import create_share

    body = body or ShareLinkRequest()
    if body.audience == "link" and body.access_mode == "edit":
        raise HTTPException(422, "Choose a person or group for edit access.", headers=HEADERS)
    if body.audience == "link" and (body.allow_save or body.allow_copy):
        raise HTTPException(
            422, "Anyone with a link can only view this itinerary.", headers=HEADERS
        )
    if (body.audience == "person") != (body.recipient_user_id is not None):
        raise HTTPException(
            422,
            "Choose one verified WhatsApp recipient for a person invitation.",
            headers=HEADERS,
        )
    try:
        async with coordinator._unit_of_work() as uow:
            repo = uow.repository
            scope = await _owner_scope(repo, token)
            recipient_identity = None
            recipient_person = None
            if body.recipient_user_id is not None:
                recipient_identity = await repo.session.scalar(
                    select(ChannelIdentity).where(
                        ChannelIdentity.tenant_id == scope[0],
                        ChannelIdentity.user_id == body.recipient_user_id,
                        ChannelIdentity.provider == "whatsapp",
                        ChannelIdentity.channel == Channel.WHATSAPP,
                    )
                )
                if recipient_identity is None or body.recipient_user_id == scope[1]:
                    raise ValueError("Choose a verified WhatsApp recipient in your VAYCA space.")
                from vayca_agent.services.social import ensure_user_person

                recipient_person = await ensure_user_person(repo, scope[0], body.recipient_user_id)
            from vayca_agent.services.social import create_share

            result = await create_share(
                repo,
                scope[0],
                scope[1],
                scope[2],
                permissions={
                    "view": True,
                    "save": body.allow_save,
                    "copy": body.allow_copy,
                    "edit": body.access_mode == "edit",
                },
                expires_in=timedelta(seconds=body.expires_in_seconds)
                if body.expires_in_seconds is not None
                else None,
                max_claims=100 if body.audience == "group" else 1,
                intended_person_id=recipient_person.id if recipient_person else None,
                recipient_binding=(
                    recipient_identity.external_identity if recipient_identity else None
                ),
                channel="whatsapp",
                include_dates=True,
            )
            grant = await repo.session.get(ShareGrant, result["grant_id"])
            grant.preview_json = {
                **grant.preview_json,
                "audience": body.audience,
                **({"recipient_name": recipient_person.display_name} if recipient_person else {}),
            }
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc
    share_token = result.pop("token", None)
    if share_token:
        prefix = "share" if body.audience == "link" else "invite"
        trip_reference = "shared" if prefix == "share" else scope[2]
        base_url = str(request.base_url).rstrip("/")
        result["share_url"] = f"{base_url}/itinerary?trip={trip_reference}#{prefix}:{share_token}"
    return JSONResponse(jsonable_encoder(result), headers=HEADERS)


@router.get("/api/share-recipients")
async def browser_share_recipients(auth=Depends(access)):
    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            scope = await _owner_scope(uow.repository, token)
            rows = (
                await uow.repository.session.execute(
                    select(ChannelIdentity, User)
                    .join(
                        User,
                        (User.tenant_id == ChannelIdentity.tenant_id)
                        & (User.id == ChannelIdentity.user_id),
                    )
                    .where(
                        ChannelIdentity.tenant_id == scope[0],
                        ChannelIdentity.provider == "whatsapp",
                        ChannelIdentity.channel == Channel.WHATSAPP,
                        ChannelIdentity.user_id.is_not(None),
                        ChannelIdentity.user_id != scope[1],
                    )
                    .order_by(User.display_name, ChannelIdentity.created_at)
                )
            ).all()
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    recipients = {}
    for _, user in rows:
        recipients.setdefault(str(user.id), {"user_id": user.id, "display_name": user.display_name})
    return JSONResponse(
        jsonable_encoder({"recipients": list(recipients.values())}), headers=HEADERS
    )


async def _owner_scope(repo, token):
    if token.startswith("share:"):
        raise TenantScopeError("Only the trip owner can manage links.")
    decision = await itinerary_scope(repo, token, required="edit")
    if decision["mode"] != "owner":
        raise TenantScopeError("Only the trip owner can manage links.")
    return decision["scope"]


@router.get("/api/invitation")
async def invitation_preview(request: Request, active=Depends(get_container)):
    from vayca_agent.services.social import preview_share

    token = request.headers.get("authorization", "")
    if not token.startswith("Bearer invite:") or len(token) > 120:
        raise HTTPException(401, "Invitation unavailable.", headers=HEADERS)
    coordinator = getattr(active.coordinator, "coordinator", active.coordinator)
    try:
        async with coordinator._unit_of_work() as uow:
            result = await preview_share(uow.repository, token.removeprefix("Bearer invite:"))
    except TenantScopeError as exc:
        raise HTTPException(401, "Invitation unavailable.", headers=HEADERS) from exc
    return JSONResponse(jsonable_encoder(result), headers=HEADERS)


@router.get("/api/shares")
async def browser_shares(auth=Depends(access)):
    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            scope = await _owner_scope(uow.repository, token)
            grants = (
                await uow.repository.session.scalars(
                    select(ShareGrant)
                    .where(
                        ShareGrant.tenant_id == scope[0],
                        ShareGrant.trip_id == scope[2],
                        ShareGrant.creator_user_id == scope[1],
                    )
                    .order_by(ShareGrant.created_at.desc())
                )
            ).all()
            result = [
                {
                    "grant_id": grant.id,
                    "access_mode": "edit" if grant.permission_set.get("edit") else "view",
                    "can_save": bool(grant.permission_set.get("save")),
                    "can_copy": bool(grant.permission_set.get("copy")),
                    "audience": grant.preview_json.get(
                        "audience", "person" if grant.intended_person_id else "link"
                    ),
                    "recipient_name": grant.preview_json.get("recipient_name"),
                    "expires_at": grant.expires_at,
                    "revoked_at": grant.revoked_at,
                    "created_at": grant.created_at,
                    "claims_count": grant.claims_count,
                    "max_claims": grant.max_claims,
                }
                for grant in grants
            ]
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    return JSONResponse(jsonable_encoder({"shares": result}), headers=HEADERS)


@router.delete("/api/shares/{grant_id}")
async def revoke_browser_share(grant_id: UUID, auth=Depends(access)):
    from vayca_agent.services.social import revoke_share_by_id

    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            scope = await _owner_scope(uow.repository, token)
            result = await revoke_share_by_id(uow.repository, *scope, grant_id)
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    return JSONResponse(result, headers=HEADERS)


@router.post("/api/preserve")
async def preserve_browser_link(request: Request, body: PreserveLinkRequest, auth=Depends(access)):
    from vayca_agent.services.social import create_access_session, resolve_access_session

    coordinator, _, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            repo = uow.repository
            scope = await _owner_scope(repo, token)
            if body.rotate:
                sessions = await repo.session.scalars(
                    select(TripAccessSession)
                    .where(
                        TripAccessSession.tenant_id == scope[0],
                        TripAccessSession.user_id == scope[1],
                        TripAccessSession.trip_id == scope[2],
                        TripAccessSession.revoked_at.is_(None),
                    )
                    .with_for_update()
                )
                for session in sessions:
                    session.revoked_at = datetime.now(UTC)
                conversations = await repo.session.scalars(
                    select(Conversation)
                    .where(
                        Conversation.tenant_id == scope[0],
                        Conversation.owner_user_id == scope[1],
                        Conversation.metadata_json["itinerary_grant"]["trip_id"].as_string()
                        == str(scope[2]),
                    )
                    .with_for_update()
                )
                for conversation in conversations:
                    metadata = dict(conversation.metadata_json or {})
                    if metadata.get("itinerary_grant", {}).get("trip_id") == str(scope[2]):
                        metadata.pop("itinerary_grant")
                        conversation.metadata_json = metadata
            else:
                try:
                    current = await resolve_access_session(repo, token, required="edit")
                    session = await repo.session.get(TripAccessSession, current["session_id"])
                    session.expires_at = None
                except TenantScopeError:
                    token = ""
            if body.rotate or not token:
                session_result = await create_access_session(
                    repo, *scope, mode="edit", expires_in=None
                )
                token = session_result["token"]
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    return JSONResponse(
        {"url": str(request.base_url).rstrip("/") + f"/itinerary?trip={scope[2]}#{token}"},
        headers=HEADERS,
    )


@router.post("/api/duplicates/cleanup")
async def cleanup_duplicates(data: DuplicateCleanupRequest, auth=Depends(access)):
    coordinator, scope, token = auth
    if token.startswith("share:"):
        raise HTTPException(
            403, "A shared itinerary cannot clean up duplicate plans.", headers=HEADERS
        )
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            result = await hide_duplicate_items(
                uow.repository,
                *scope,
                data.item_ids,
                data.expected_revision,
                data.request_id,
            )
        return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/api/items")
async def add_item(data: PlanCreate, auth=Depends(access)):
    return await write_plan(data, auth)


@router.post("/api/replan")
async def replan(data: ReplanInput, auth=Depends(access)):
    coordinator, scope, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            validate_operation_binding(
                data,
                trip_id=scope[2],
                user_id=scope[1],
                access_id=decision["access_id"],
                access_mode=decision["mode"],
            )
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            if conversation is None:
                raise ValueError("Open the itinerary from WhatsApp before requesting a replan.")
            view = await agenda(uow.repository, *scope)
            result = await create_replan_proposal(
                uow.repository,
                conversation,
                tenant_id=scope[0],
                user_id=scope[1],
                trip_id=scope[2],
                view=view,
                data=data,
                weather=(
                    None
                    if data.selected_option_id is not None
                    else await fetch_replan_weather(coordinator, view, data)
                ),
            )
        return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Itinerary not available", headers=HEADERS) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/api/replan/accept")
async def accept_replan(data: ReplanAccept, auth=Depends(access)):
    coordinator, scope, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            validate_operation_binding(
                data,
                trip_id=scope[2],
                user_id=scope[1],
                access_id=decision["access_id"],
                access_mode=decision["mode"],
            )
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            if conversation is None:
                raise ValueError("This replan proposal is no longer available.")
            result = await apply_replan(
                uow.repository,
                *scope,
                conversation,
                data,
            )
        return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Itinerary not available", headers=HEADERS) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/api/reorder")
async def reorder(data: PlanReorder, auth=Depends(access)):
    coordinator, scope, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            # Revalidate inside the write transaction; scope never comes from the body.
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            validate_operation_binding(
                data,
                trip_id=decision["scope"][2],
                user_id=decision["scope"][1],
                access_id=decision["access_id"],
                access_mode=decision["mode"],
            )
            result = await reorder_plans(uow.repository, *scope, data)
        return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Itinerary not available", headers=HEADERS) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/api/undo")
async def undo(data: PlanUndo, auth=Depends(access)):
    coordinator, scope, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            validate_operation_binding(
                data,
                trip_id=scope[2],
                user_id=scope[1],
                access_id=decision["access_id"],
                access_mode=decision["mode"],
            )
            result = await undo_plans(uow.repository, *scope, data)
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            if conversation is not None:
                last = (conversation.metadata_json or {}).get("last_replan_change")
                if isinstance(last, Mapping) and last.get("snapshot_id") == str(data.snapshot_id):
                    conversation.metadata_json = {
                        **conversation.metadata_json,
                        "last_replan_change": None,
                    }
        return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Itinerary not available", headers=HEADERS) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/api/drafts/{draft_id}/days/{day}/approve")
async def approve_day(draft_id: UUID, day: date, data: DraftDayApproval, auth=Depends(access)):
    coordinator, scope, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            validate_operation_binding(
                data,
                trip_id=scope[2],
                user_id=scope[1],
                access_id=decision["access_id"],
                access_mode=decision["mode"],
            )
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            draft = await get_or_freeze_draft(
                uow.repository,
                conversation,
                tenant_id=scope[0],
                actor_user_id=scope[1],
                trip_id=scope[2],
            )
            if draft is None:
                raise ValueError("This draft is no longer available. Refresh your itinerary.")
            result = await approve_draft_day(
                uow.repository,
                conversation,
                tenant_id=scope[0],
                user_id=scope[1],
                trip_id=scope[2],
                draft=draft,
                draft_id=draft_id,
                day=day,
                data=data.model_copy(
                    update={
                        "trip_id": scope[2],
                        "actor_user_id": scope[1],
                        "access_id": decision["access_id"],
                        "access_mode": decision["mode"],
                    }
                ),
                access_id=decision["access_id"],
                access_mode=decision["mode"],
            )
        return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Itinerary not available", headers=HEADERS) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.post("/api/recommendations")
async def recommendations(data: RecommendationRequest, auth=Depends(access)):
    coordinator, _, token = auth
    async with coordinator._unit_of_work() as uow:
        await itinerary_scope(uow.repository, token)
    raise HTTPException(
        409,
        "Let's plan in WhatsApp. Send ‘Plan my trip’ there to choose what you enjoy, "
        "then return here to review and approve your draft.",
        headers=HEADERS,
    )


@router.post("/api/ask")
async def ask_vayca(data: AskRequest, auth=Depends(access)):
    coordinator, _, token = auth
    if token.startswith("share:"):
        raise HTTPException(
            403, "A shared itinerary cannot ask about private trip context.", headers=HEADERS
        )
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            if conversation is None:
                raise ValueError("Open the itinerary from WhatsApp before asking about this trip.")
            view = await agenda(uow.repository, *scope)
            input_revision = view["trip"].get("revision")
            stored = _question_result(conversation, scope[2], scope[1])
            if isinstance(stored, Mapping) and stored.get("request_id") == str(data.request_id):
                if stored.get("question") != data.question or stored.get("target_item_id") != (
                    str(data.target_item_id) if data.target_item_id else None
                ):
                    raise PlanConflict("This question request was already used.")
                if stored.get("input_revision") != input_revision:
                    raise PlanConflict("Your itinerary changed. Ask again for fresh options.")
                recent = _recent_question(conversation, scope[2], scope[1])
                if recent:
                    return JSONResponse(recent, headers=HEADERS)
                raise PlanConflict("These answers expired. Ask the question again.")
            if data.target_item_id is not None:
                target = next(
                    (item for item in view["items"] if item["id"] == str(data.target_item_id)),
                    None,
                )
                if (
                    target is None
                    or target["kind"] == "flight"
                    or target["status"] != "planned"
                    or not target["editable"]
                    or not target["starts_at"]
                    or datetime.fromisoformat(target["starts_at"]) <= datetime.now(UTC)
                ):
                    raise ValueError("Choose a future planned stop to replace.")

        result = await recommend_places(
            coordinator,
            scope,
            data.question,
            mode=RecommendationMode.SAFE,
            run_id=str(data.request_id),
        )

        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            if conversation is None:
                raise ValueError("Open the itinerary from WhatsApp before asking about this trip.")
            current = await agenda(uow.repository, *scope)
            if current["trip"].get("revision") != input_revision:
                raise PlanConflict(
                    "Your itinerary changed while I searched. Ask again for fresh options."
                )
            stored = _question_result(conversation, scope[2], scope[1])
            if isinstance(stored, Mapping) and stored.get("request_id") == str(data.request_id):
                if stored.get("question") != data.question or stored.get("target_item_id") != (
                    str(data.target_item_id) if data.target_item_id else None
                ):
                    raise PlanConflict("This question request was already used.")
                recent = _recent_question(conversation, scope[2], scope[1])
                if recent:
                    return JSONResponse(recent, headers=HEADERS)
                raise PlanConflict("These answers expired. Ask the question again.")
            options = [
                {**option, "option_id": str(uuid4())} for option in result.get("options", [])
            ]
            answer = {
                "schema": "itinerary-question.v1",
                "trip_id": str(scope[2]),
                "user_id": str(scope[1]),
                "question": data.question,
                "request_id": str(data.request_id),
                "target_item_id": str(data.target_item_id) if data.target_item_id else None,
                "input_revision": str(input_revision) if input_revision else None,
                "options": options,
                "recommendation": result.get("recommendation"),
                "checked_at": result.get("checked_at"),
                "notice": result.get("notice"),
                "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            }
            metadata = conversation.metadata_json or {}
            results = metadata.get("itinerary_ask_results")
            results = dict(results) if isinstance(results, Mapping) else {}
            trip_results = results.get(str(scope[2]))
            trip_results = dict(trip_results) if isinstance(trip_results, Mapping) else {}
            trip_results[str(scope[1])] = answer
            results[str(scope[2])] = trip_results
            conversation.metadata_json = {**metadata, "itinerary_ask_results": results}
        return JSONResponse(answer, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(
            403, "This itinerary is not available for questions.", headers=HEADERS
        ) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except FailureAttributionError as exc:
        raise HTTPException(503, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


class DraftSubstitution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_url: str = Field(min_length=1, max_length=2048)
    replacement_url: str | None = Field(default=None, min_length=1, max_length=2048)
    trip_id: UUID | None = None
    actor_user_id: UUID | None = None
    access_id: UUID | None = None
    access_mode: str | None = Field(default=None, pattern="^(owner|edit)$")


@router.post("/api/substitute")
async def substitute(data: DraftSubstitution, auth=Depends(access)):
    coordinator, scope, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token, required="edit")
            scope = decision["scope"]
            validate_operation_binding(
                data,
                trip_id=scope[2],
                user_id=scope[1],
                access_id=decision["access_id"],
                access_mode=decision["mode"],
            )
            conversation = await _draft_conversation(uow.repository, scope, token, lock=True)
            draft = await get_or_freeze_draft(
                uow.repository,
                conversation,
                tenant_id=scope[0],
                actor_user_id=scope[1],
                trip_id=scope[2],
            )
            if not draft:
                raise ValueError("This draft is no longer available. Refresh your itinerary.")
            current = await agenda(uow.repository, *scope)
            draft = {
                **draft,
                "options": _draft_options(draft, current["trip"]["destination"]),
            }
            preferences = SightseeingPreferences(**draft["itinerary"]["preferences"])
            itinerary = build_day_draft(
                draft["options"],
                current,
                preferences,
                passive_signals=draft["itinerary"].get("passive_signals"),
            )
            selected = {
                draft["options"][index]["source_url"]: day["date"]
                for day in itinerary["days"]
                for index in day["option_indices"]
            }
            original = next(
                (o for o in draft["options"] if o["source_url"] == data.source_url), None
            )
            replacement = next(
                (o for o in draft["options"] if o["source_url"] == data.replacement_url), None
            )
            if (
                data.source_url not in selected
                or data.replacement_url in selected
                or not original
                or (
                    data.replacement_url is not None
                    and (not replacement or original.get("kind") != replacement.get("kind"))
                )
            ):
                raise ValueError("These choices have changed. Refresh and choose a new substitute.")
            options = [
                replacement if o["source_url"] == data.source_url else o
                for o in draft["options"]
                if o["source_url"] != data.replacement_url
                and (replacement is not None or o["source_url"] != data.source_url)
            ]
            updated = build_day_draft(
                options,
                current,
                preferences,
                passive_signals=draft["itinerary"].get("passive_signals"),
            )
            if replacement is not None and not any(
                day["date"] == selected[data.source_url]
                and any(
                    options[i]["source_url"] == data.replacement_url for i in day["option_indices"]
                )
                for day in updated["days"]
            ):
                raise ValueError("That place does not fit this day. Try another substitute.")
            result = evolve_draft(
                draft,
                options=options,
                itinerary=updated,
                actor_user_id=scope[1],
                operation="substitute" if replacement is not None else "reject",
                details={
                    "source_url": data.source_url,
                    "replacement_url": data.replacement_url,
                },
            )
            store_draft(conversation, scope[2], result)
            await uow.repository.create_audit_log(
                scope[0],
                actor_user_id=scope[1],
                event_type=(
                    "agent.plan_substituted" if replacement is not None else "agent.plan_rejected"
                ),
                entity_type="trip",
                entity_id=scope[2],
                details={
                    "source_url": data.source_url,
                    "replacement_url": data.replacement_url,
                    "trip_id": str(scope[2]),
                    "draft_id": result["draft_id"],
                    "draft_version": result["version"],
                    "provenance": result["provenance"],
                },
            )
            metadata = dict(conversation.metadata_json or {})
            metadata["recommendation_options"] = {
                **result,
                "trip_id": str(scope[2]),
                "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
            }
            conversation.metadata_json = metadata
        return JSONResponse(result, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(401, "Open a fresh itinerary link.", headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc


@router.put("/api/items/{item_id}")
async def update_item(item_id: UUID, data: PlanEdit, auth=Depends(access)):
    return await write_plan(data, auth, item_id=item_id)


async def write_plan(data, auth, item_id=None):
    coordinator, scope, token = auth
    try:
        async with coordinator._unit_of_work() as uow:
            # Revalidate within the write transaction; ownership is never taken from the body.
            await itinerary_scope(uow.repository, token, required="edit")
            item = await save_plan(
                uow.repository,
                *scope,
                data,
                item_id=item_id,
                expected_revision=getattr(data, "expected_revision", None),
                request_id=getattr(data, "request_id", None),
            )
        return JSONResponse(item, headers=HEADERS)
    except TenantScopeError as exc:
        raise HTTPException(404, "Plan not available", headers=HEADERS) from exc
    except PlanConflict as exc:
        raise HTTPException(409, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc
