"""Trip-scoped editor API. Never accepts user/tenant ownership headers."""

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from vayca_agent.api.dependencies import get_container
from vayca_agent.db.models import Conversation, Person, ShareGrant, TripAccessSession, TripItem
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.recommendation.geography import in_destination_or_day_trip, split_destination_names
from vayca_agent.recommendation.models import SightseeingPreferences
from vayca_agent.services.flight_alerts import live_flight_states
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
    reorder_plans,
    save_plan,
    undo_plans,
    validate_operation_binding,
)
from vayca_agent.services.recommendations import RecommendationRequest
from vayca_agent.services.shared_context import (
    compile_trip_context,
    personalization_person_ids,
    project_trip_personalization,
)
from vayca_agent.services.sightseeing import build_day_draft

router = APIRouter(prefix="/itinerary", tags=["itinerary"])
ASSETS = Path(__file__).parents[1] / "static" / "itinerary"


class ShareLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expires_in_seconds: int | None = Field(default=None, ge=1, le=90 * 24 * 60 * 60)
    audience: Literal["link", "person", "group"] = "link"
    access_mode: Literal["view", "edit"] = "view"


class PreserveLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rotate: bool = False


class DuplicateCleanupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_ids: list[UUID] = Field(min_length=1, max_length=100)
    expected_revision: datetime
    request_id: UUID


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
        if str(trip_id) not in (drafts if isinstance(drafts, Mapping) else {}):
            if not isinstance(recent, Mapping) or recent.get("trip_id") != str(trip_id):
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


async def _trip_personalization(repo, scope):
    compiled = await compile_trip_context(
        repo,
        scope[0],
        scope[1],
        scope[2],
        "itinerary",
        include_actor_private=True,
    )
    person_ids = personalization_person_ids(compiled)
    people = (
        (
            await repo.session.execute(
                select(Person).where(
                    Person.tenant_id == scope[0],
                    Person.id.in_(list(person_ids)),
                )
            )
        )
        .scalars()
        .all()
        if person_ids
        else []
    )
    return project_trip_personalization(
        compiled,
        person_labels={person.id: person.display_name for person in people},
    )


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
            result["personalization"] = None
            result["live_flights"] = None
            result["last_synced_at"] = datetime.now(UTC).isoformat()
            result["sync_age_seconds"] = 0
            for item in result["items"]:
                item.pop("photo_available", None)
            return JSONResponse(result, headers=HEADERS)
        decision = await itinerary_scope(uow.repository, token)
        scope = decision["scope"]
        result = await agenda(uow.repository, *scope)
        result["trip"]["access_mode"] = decision["mode"]
        result["trip"]["can_share"] = decision["mode"] == "owner"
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
        result["personalization"] = None
        result["live_flights"] = None
        if decision["mode"] != "view":
            try:
                result["personalization"] = await _trip_personalization(uow.repository, scope)
            except (PermissionError, TenantScopeError):
                result["personalization"] = None
            result["live_flights"] = await live_flight_states(uow.repository, scope[0], scope[2])
        result["last_synced_at"] = datetime.now(UTC).isoformat()
        result["sync_age_seconds"] = 0
    return JSONResponse(result, headers=HEADERS)


@router.get("/api/items/{item_id}/photo", include_in_schema=False)
async def item_photo(item_id: UUID, auth=Depends(access)):
    """Serve one private source image without exposing its storage key."""

    coordinator, scope, token = auth
    if token.startswith("share:"):
        raise HTTPException(404, "Itinerary photo unavailable.", headers=HEADERS)
    try:
        async with coordinator._unit_of_work() as uow:
            decision = await itinerary_scope(uow.repository, token)
            if decision["mode"] != "owner":
                raise TenantScopeError("itinerary photo is owner-only")
            item = await uow.repository.session.scalar(
                select(TripItem).where(
                    TripItem.tenant_id == scope[0],
                    TripItem.trip_id == scope[2],
                    TripItem.id == item_id,
                )
            )
            if item is None:
                raise TenantScopeError("itinerary photo is not available")
            raw_attachment_id = (item.metadata_json or {}).get("source_attachment_id")
            try:
                attachment_id = UUID(str(raw_attachment_id))
            except (TypeError, ValueError) as exc:
                raise TenantScopeError("itinerary photo is not available") from exc
            attachment = await coordinator.owned_attachment(scope[0], scope[1], attachment_id)
            content_type = attachment.content_type.partition(";")[0].strip().casefold()
            if not content_type.startswith("image/") or not attachment.storage_key:
                raise TenantScopeError("itinerary photo is not available")
            content = await coordinator.provider_registry.storage.get(attachment.storage_key)
            if content is None:
                raise TenantScopeError("itinerary photo is not available")
    except TenantScopeError as exc:
        raise HTTPException(404, "Itinerary photo unavailable.", headers=HEADERS) from exc
    return Response(
        content=content,
        media_type=content_type,
        headers={**HEADERS, "Content-Disposition": "inline"},
    )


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
    try:
        async with coordinator._unit_of_work() as uow:
            scope = await _owner_scope(uow.repository, token)
            result = await create_share(
                uow.repository,
                scope[0],
                scope[1],
                scope[2],
                permissions={
                    "view": True,
                    "save": False,
                    "copy": False,
                    "edit": body.access_mode == "edit",
                },
                expires_in=timedelta(seconds=body.expires_in_seconds)
                if body.expires_in_seconds is not None
                else None,
                max_claims=100 if body.audience == "group" else 1,
                channel="link",
                include_dates=True,
            )
            grant = await uow.repository.session.get(ShareGrant, result["grant_id"])
            grant.preview_json = {**grant.preview_json, "audience": body.audience}
    except TenantScopeError as exc:
        raise HTTPException(403, str(exc), headers=HEADERS) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc), headers=HEADERS) from exc
    share_token = result.pop("token", None)
    if share_token:
        prefix = "share" if body.audience == "link" else "invite"
        result["share_url"] = (
            str(request.base_url).rstrip("/") + f"/itinerary?trip={scope[2]}#{prefix}:{share_token}"
        )
    return JSONResponse(jsonable_encoder(result), headers=HEADERS)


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
                    "audience": grant.preview_json.get(
                        "audience", "person" if grant.intended_person_id else "link"
                    ),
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
                weather=await fetch_replan_weather(coordinator, view, data),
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
