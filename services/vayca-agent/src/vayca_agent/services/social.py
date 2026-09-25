"""Domain services for graph identity, secure trip sharing, and social actions."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import aliased

from vayca_agent.db.models import (
    ChannelIdentity,
    ContextMembership,
    DomainEvent,
    FriendRequest,
    GraphDimension,
    GraphEntity,
    GraphEntityType,
    GraphRelationship,
    GraphRelationshipType,
    Invitation,
    Person,
    PlaceRecord,
    ShareGrant,
    Signal,
    SignalType,
    Trip,
    TripAccess,
    TripAccessSession,
    TripDependency,
    TripItem,
    TripItemTraveler,
    TripLineage,
    TripMember,
    TripPerson,
    TripSave,
    TripTraveler,
    UserPersonLink,
)
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.domain.enums import Channel, TripStatus

DEFAULT_PERMISSIONS = {
    "view": True,
    "save": True,
    "copy": True,
    "join": False,
    "edit": False,
    "manage": False,
}
PERMISSION_KEYS = frozenset(DEFAULT_PERMISSIONS)
SHARED_COPY_PLAN_METADATA = frozenset(
    {
        "plan_status",
        "plan_travel_minutes",
        "plan_travel_mode",
        "plan_travel_source",
        "plan_note",
        "plan_order",
        "plan_order_date",
        "place_id",
        "canonical_place_id",
        "latitude",
        "longitude",
        "plan_managed",
    }
)


class ShareUnavailable(TenantScopeError):
    """A share cannot be previewed or claimed without revealing why."""


class ShareConflict(ValueError):
    """A share mutation conflicts with an existing lifecycle state."""


def _now() -> datetime:
    return datetime.now(UTC)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _binding_hash(binding: str) -> str:
    return _token_hash(binding)


def _permissions(value: dict[str, bool] | None) -> dict[str, bool]:
    requested = dict(value or {})
    unknown = set(requested) - PERMISSION_KEYS
    if unknown:
        raise ValueError("unknown trip share permission")
    result = {
        key: bool(requested.get(key, default)) for key, default in DEFAULT_PERMISSIONS.items()
    }
    if not result["view"]:
        raise ValueError("trip share must include view permission")
    if result["manage"]:
        result.update({"edit": True, "view": True})
    return result


async def _registry_row(repo, model, tenant_id: UUID, key: str, **values: Any):
    row, _ = await repo._insert_idempotent(
        model,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "key": key,
            **values,
        },
        ("tenant_id", "key"),
    )
    return row


async def ensure_entity_type(repo, tenant_id: UUID, key: str, *, name: str | None = None):
    return await _registry_row(
        repo,
        GraphEntityType,
        tenant_id,
        key,
        name=name or key.replace("_", " ").title(),
    )


async def ensure_relationship_type(repo, tenant_id: UUID, key: str, *, symmetric: bool = False):
    return await _registry_row(
        repo,
        GraphRelationshipType,
        tenant_id,
        key,
        name=key.replace("_", " ").title(),
        directionality="symmetric" if symmetric else "directed",
        supports_dimension=key in {"TRUSTS", "SIMILAR_TASTE"},
        supports_strength=key in {"TRUSTS", "SIMILAR_TASTE"},
        supports_confidence=True,
    )


async def ensure_dimension(repo, tenant_id: UUID, key: str, *, name: str | None = None):
    return await _registry_row(
        repo,
        GraphDimension,
        tenant_id,
        key,
        name=name or key.replace("_", " ").title(),
    )


async def ensure_entity(
    repo,
    tenant_id: UUID,
    entity_type_key: str,
    canonical_ref: str,
    display_name: str,
    *,
    properties: dict[str, Any] | None = None,
):
    entity_type = await ensure_entity_type(repo, tenant_id, entity_type_key)
    row, _ = await repo._insert_idempotent(
        GraphEntity,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "entity_type_id": entity_type.id,
            "canonical_ref": canonical_ref,
            "display_name": display_name[:300],
            "properties_json": dict(properties or {}),
            "schema_version": "v1",
        },
        ("tenant_id", "entity_type_id", "canonical_ref"),
    )
    return row


async def ensure_user_person(repo, tenant_id: UUID, user_id: UUID) -> Person:
    link = (
        await repo.session.execute(
            select(UserPersonLink).where(
                UserPersonLink.tenant_id == tenant_id,
                UserPersonLink.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if link is not None:
        person = (
            await repo.session.execute(
                select(Person).where(
                    Person.tenant_id == tenant_id,
                    Person.id == link.person_id,
                )
            )
        ).scalar_one_or_none()
        if person is not None:
            return person
    user = await repo.get_user(tenant_id, user_id)
    if user is None:
        raise TenantScopeError("user is not in tenant scope")
    person_id = uuid5(NAMESPACE_URL, f"vayca:person:{tenant_id}:{user_id}")
    entity = await ensure_entity(
        repo,
        tenant_id,
        "PERSON",
        f"user:{user_id}",
        user.display_name,
    )
    person, _ = await repo._insert_idempotent(
        Person,
        {
            "id": person_id,
            "tenant_id": tenant_id,
            "graph_entity_id": entity.id,
            "display_name": user.display_name,
            "linked_user_id": user_id,
            "created_by_user_id": user_id,
            "status": "claimed",
            "metadata_json": {},
        },
        ("tenant_id", "graph_entity_id"),
    )
    await repo._insert_idempotent(
        UserPersonLink,
        {
            "id": uuid5(NAMESPACE_URL, f"vayca:user-person:{tenant_id}:{user_id}"),
            "tenant_id": tenant_id,
            "user_id": user_id,
            "person_id": person.id,
            "link_type": "account",
            "verified_at": _now(),
        },
        ("tenant_id", "user_id", "person_id"),
    )
    return person


async def create_person(
    repo,
    tenant_id: UUID,
    created_by_user_id: UUID,
    display_name: str,
    *,
    metadata: dict[str, Any] | None = None,
) -> Person:
    """Create a non-user person owned by the creating account."""

    user = await repo.get_user(tenant_id, created_by_user_id)
    normalized = " ".join(display_name.split())
    if user is None:
        raise TenantScopeError("user is not in tenant scope")
    if not normalized:
        raise ValueError("display_name is required")
    person_id = uuid4()
    entity = await ensure_entity(
        repo,
        tenant_id,
        "PERSON",
        f"person:{person_id}",
        normalized,
        properties={"created_by_user_id": str(created_by_user_id)},
    )
    person = Person(
        id=person_id,
        tenant_id=tenant_id,
        graph_entity_id=entity.id,
        display_name=normalized[:200],
        created_by_user_id=created_by_user_id,
        metadata_json=dict(metadata or {}),
    )
    repo.session.add(person)
    await repo.session.flush()
    return person


async def resolve_verified_contact(
    repo,
    tenant_id: UUID,
    owner_user_id: UUID,
    display_name: str,
    *,
    provider: str,
    channel,
):
    """Resolve only a named identity already verified on the same channel."""

    query = " ".join(display_name.split()).casefold()
    identities = (
        await repo.session.execute(
            select(ChannelIdentity).where(
                ChannelIdentity.tenant_id == tenant_id,
                ChannelIdentity.provider == provider,
                ChannelIdentity.channel == channel,
                ChannelIdentity.user_id.is_not(None),
                ChannelIdentity.user_id != owner_user_id,
            )
        )
    ).scalars()
    matches = [
        identity
        for identity in identities
        if identity.display_name and " ".join(identity.display_name.split()).casefold() == query
    ]
    user_ids = {identity.user_id for identity in matches}
    if len(user_ids) > 1:
        return {"status": "ambiguous"}
    if len(user_ids) == 1:
        identity = next(identity for identity in matches if identity.user_id in user_ids)
        return {
            "status": "resolved",
            "identity": identity,
            "person": await ensure_user_person(repo, tenant_id, identity.user_id),
        }
    people = (
        await repo.session.execute(select(Person).where(Person.tenant_id == tenant_id))
    ).scalars()
    if any(" ".join(person.display_name.split()).casefold() == query for person in people):
        return {"status": "unlinked"}
    return {"status": "not_found"}


async def _trip_entity(repo, tenant_id: UUID, trip) -> GraphEntity:
    return await ensure_entity(
        repo,
        tenant_id,
        "TRIP",
        f"trip:{trip.id}",
        trip.name,
        properties={"destination": trip.destination},
    )


async def _relationship(
    repo,
    tenant_id: UUID,
    source_entity_id: UUID,
    target_entity_id: UUID,
    relationship_key: str,
    *,
    dimension_id: UUID | None = None,
    context_entity_id: UUID | None = None,
    properties: dict[str, Any] | None = None,
    created_by_user_id: UUID | None = None,
    symmetric: bool = False,
):
    relationship_type = await ensure_relationship_type(
        repo, tenant_id, relationship_key, symmetric=symmetric
    )
    dedupe_key = hashlib.sha256(
        ":".join(
            str(value)
            for value in (
                source_entity_id,
                target_entity_id,
                relationship_type.id,
                dimension_id or "",
                context_entity_id or "",
            )
        ).encode("ascii")
    ).hexdigest()
    row, inserted = await repo._insert_idempotent(
        GraphRelationship,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "source_entity_id": source_entity_id,
            "target_entity_id": target_entity_id,
            "relationship_type_id": relationship_type.id,
            "dedupe_key": dedupe_key,
            "dimension_id": dimension_id,
            "context_entity_id": context_entity_id,
            "properties_json": dict(properties or {}),
            "provenance_json": {"source": "domain_service", "version": "v1"},
            "created_by_user_id": created_by_user_id,
        },
        ("tenant_id", "dedupe_key"),
    )
    if not inserted and row.status != "active":
        row.status = "active"
    return row


async def _event(
    repo,
    tenant_id: UUID,
    event_type: str,
    aggregate_type: str,
    aggregate_id: UUID | None,
    *,
    actor_user_id: UUID | None = None,
    payload: dict[str, Any] | None = None,
    correlation_id: UUID | None = None,
    idempotency_key: str | None = None,
):
    values = {
        "id": uuid4(),
        "tenant_id": tenant_id,
        "event_type": event_type,
        "aggregate_type": aggregate_type,
        "aggregate_id": aggregate_id,
        "actor_user_id": actor_user_id,
        "payload": dict(payload or {}),
        "correlation_id": correlation_id,
        "idempotency_key": idempotency_key,
    }
    if idempotency_key:
        row, _ = await repo._insert_idempotent(
            DomainEvent, values, ("tenant_id", "idempotency_key")
        )
        return row
    row = DomainEvent(**values)
    repo.session.add(row)
    await repo.session.flush()
    return row


async def create_share(
    repo,
    tenant_id: UUID,
    owner_user_id: UUID,
    trip_id: UUID,
    *,
    permissions: dict[str, bool] | None = None,
    expires_in: timedelta | None = timedelta(days=30),
    max_claims: int = 1,
    intended_person_id: UUID | None = None,
    recipient_binding: str | None = None,
    channel: str = "link",
    include_dates: bool = False,
    idempotency_key: str | None = None,
):
    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None or trip.owner_user_id != owner_user_id:
        raise TenantScopeError("trip is not available")
    if expires_in is not None and (expires_in <= timedelta(0) or expires_in > timedelta(days=90)):
        raise ValueError("share expiration must be between one second and 90 days")
    if not 1 <= max_claims <= 100:
        raise ValueError("max_claims must be between 1 and 100")
    permission_set = _permissions(permissions)
    if intended_person_id is not None:
        person = await repo.session.get(Person, intended_person_id)
        if person is None or person.tenant_id != tenant_id:
            raise TenantScopeError("intended person is not in tenant scope")
        if not recipient_binding:
            raise ValueError("recipient_binding is required for a recipient-bound share")
        if idempotency_key:
            existing = (
                await repo.session.execute(
                    select(Invitation).where(
                        Invitation.tenant_id == tenant_id,
                        Invitation.inviter_user_id == owner_user_id,
                        Invitation.person_id == intended_person_id,
                        Invitation.idempotency_key == idempotency_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing_grant = await repo.session.get(ShareGrant, existing.share_grant_id)
                if existing_grant:
                    return {
                        "token": None,
                        "expires_at": existing_grant.expires_at,
                        "permission_set": dict(existing_grant.permission_set),
                        "preview": dict(existing_grant.preview_json),
                        "grant_id": existing_grant.id,
                        "already_created": True,
                    }
    user = await repo.get_user(tenant_id, owner_user_id)
    if user is None:
        raise TenantScopeError("owner is not in tenant scope")
    token = secrets.token_urlsafe(32)
    preview = {
        "inviter_name": user.display_name,
        "trip_name": trip.name,
        "destination": trip.destination,
        "days": (trip.ends_on - trip.starts_on).days + 1,
    }
    if include_dates:
        preview.update(
            {"starts_on": trip.starts_on.isoformat(), "ends_on": trip.ends_on.isoformat()}
        )
    grant = ShareGrant(
        id=uuid4(),
        tenant_id=tenant_id,
        trip_id=trip_id,
        creator_user_id=owner_user_id,
        token_hash=_token_hash(token),
        permission_set=permission_set,
        preview_json=preview,
        intended_person_id=intended_person_id,
        recipient_binding=_binding_hash(recipient_binding) if recipient_binding else None,
        expires_at=_now() + expires_in if expires_in is not None else None,
        max_claims=max_claims,
    )
    repo.session.add(grant)
    await repo.session.flush()
    if intended_person_id is not None:
        repo.session.add(
            Invitation(
                id=uuid4(),
                tenant_id=tenant_id,
                share_grant_id=grant.id,
                inviter_user_id=owner_user_id,
                person_id=intended_person_id,
                channel=channel[:32],
                recipient_binding=_binding_hash(recipient_binding) if recipient_binding else None,
                idempotency_key=idempotency_key,
            )
        )
    await _event(
        repo,
        tenant_id,
        "TRIP_SHARE_CREATED",
        "trip",
        trip_id,
        actor_user_id=owner_user_id,
        payload={
            "permission_set": permission_set,
            "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
        },
        idempotency_key=f"share:{grant.id}:created",
    )
    return {
        "token": token,
        "expires_at": grant.expires_at,
        "permission_set": permission_set,
        "preview": preview,
        "grant_id": grant.id,
    }


async def _resolve_share(
    repo,
    token: str,
    *,
    tenant_id: UUID | None = None,
    lock: bool = False,
    allow_exhausted: bool = False,
):
    if not token or len(token) > 100:
        raise ShareUnavailable("invitation unavailable")
    statement = select(ShareGrant).where(ShareGrant.token_hash == _token_hash(token))
    if tenant_id is not None:
        statement = statement.where(ShareGrant.tenant_id == tenant_id)
    if lock:
        statement = statement.with_for_update()
    grant = (await repo.session.execute(statement)).scalar_one_or_none()
    if grant is None:
        raise ShareUnavailable("invitation unavailable")
    now = _now()
    if (
        grant.revoked_at is not None
        or grant.status != "active"
        or (grant.expires_at is not None and grant.expires_at <= now)
    ):
        raise ShareUnavailable("invitation unavailable")
    if grant.claims_count >= grant.max_claims and not allow_exhausted:
        raise ShareUnavailable("invitation unavailable")
    return grant


async def preview_share(repo, token: str):
    grant = await _resolve_share(repo, token)
    # GET only reads the bounded preview; it never consumes a claim or grants access.
    return {
        "status": "available",
        "preview": dict(grant.preview_json),
        "access_mode": "edit" if grant.permission_set.get("edit") else "view",
        "permission_set": dict(grant.permission_set),
        "max_claims": grant.max_claims,
        "expires_at": grant.expires_at,
    }


async def resolve_public_view_share(repo, token: str):
    """Resolve an explicitly unbound, view-only link for the browser viewer."""

    # Browser viewing does not consume a claim; claim exhaustion only limits the
    # separate recipient-claim flow.
    grant = await _resolve_share(repo, token, allow_exhausted=True)
    if (
        grant.preview_json.get("audience", "link") != "link"
        or grant.intended_person_id is not None
        or grant.recipient_binding is not None
        or not grant.permission_set.get("view")
        or any(
            grant.permission_set.get(permission)
            for permission in ("save", "copy", "join", "edit", "manage")
        )
    ):
        raise ShareUnavailable("shared itinerary unavailable")
    return {
        "scope": (grant.tenant_id, grant.creator_user_id, grant.trip_id),
        "grant_id": grant.id,
        "expires_at": grant.expires_at,
    }


async def _join_trip_member(
    repo, tenant_id: UUID, trip_id: UUID, user_id: UUID, owner_user_id: UUID
) -> TripMember:
    if user_id == owner_user_id:
        raise ShareConflict("trip owner is already a member")
    row, _ = await repo._insert_idempotent(
        TripMember,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "trip_id": trip_id,
            "user_id": user_id,
            "role": "member",
        },
        ("tenant_id", "trip_id", "user_id"),
    )
    return row


async def claim_share(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    token: str,
    *,
    recipient_binding: str | None = None,
    join: bool = False,
):
    grant = await _resolve_share(repo, token, tenant_id=tenant_id, lock=True, allow_exhausted=True)
    return await _claim_grant(
        repo,
        tenant_id,
        user_id,
        grant,
        recipient_binding=recipient_binding,
        join=join,
    )


async def _claim_grant(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    grant: ShareGrant,
    *,
    recipient_binding: str | None = None,
    binding_is_hashed: bool = False,
    invitation: Invitation | None = None,
    join: bool = False,
):
    if await repo.get_user(tenant_id, user_id) is None:
        raise TenantScopeError("user is not in tenant scope")
    if grant.intended_person_id is not None:
        linked_person = await repo.session.scalar(
            select(UserPersonLink.id).where(
                UserPersonLink.tenant_id == tenant_id,
                UserPersonLink.user_id == user_id,
                UserPersonLink.person_id == grant.intended_person_id,
            )
        )
        if linked_person is None:
            raise ShareUnavailable("invitation unavailable")
    if grant.recipient_binding and not secrets.compare_digest(
        grant.recipient_binding,
        recipient_binding if binding_is_hashed else _binding_hash(recipient_binding or ""),
    ):
        raise ShareUnavailable("invitation unavailable")
    if grant.recipient_binding and not binding_is_hashed:
        verified_identity = (
            await repo.session.execute(
                select(ChannelIdentity).where(
                    ChannelIdentity.tenant_id == tenant_id,
                    ChannelIdentity.external_identity == recipient_binding,
                    ChannelIdentity.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if verified_identity is None:
            raise ShareUnavailable("invitation unavailable")
    if join and not grant.permission_set.get("join"):
        raise ShareUnavailable("invitation unavailable")
    access = (
        await repo.session.execute(
            select(TripAccess)
            .where(
                TripAccess.tenant_id == tenant_id,
                TripAccess.trip_id == grant.trip_id,
                TripAccess.user_id == user_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if access is not None and access.revoked_at is None:
        if access.permission_set != grant.permission_set:
            raise ShareConflict(
                "You already have access with different permissions. "
                "Ask the owner to revoke the previous share before changing your access."
            )
        if join:
            await _join_trip_member(repo, tenant_id, grant.trip_id, user_id, grant.creator_user_id)
        return {
            "trip_id": grant.trip_id,
            "access_id": access.id,
            "permission_set": dict(access.permission_set),
            "already_claimed": True,
            "joined": join,
        }
    if grant.claims_count >= grant.max_claims:
        raise ShareUnavailable("invitation unavailable")
    if access is not None and access.source_share_grant_id == grant.id:
        raise ShareUnavailable("invitation unavailable")
    trip = await repo.get_trip(tenant_id, grant.trip_id)
    if trip is None or trip.owner_user_id != grant.creator_user_id:
        raise ShareUnavailable("invitation unavailable")
    if access is None:
        access = TripAccess(
            id=uuid4(),
            tenant_id=tenant_id,
            trip_id=grant.trip_id,
            user_id=user_id,
            source_share_grant_id=grant.id,
            permission_set=dict(grant.permission_set),
            granted_by_user_id=grant.creator_user_id,
        )
        repo.session.add(access)
    else:
        access.source_share_grant_id = grant.id
        access.permission_set = dict(grant.permission_set)
        access.granted_by_user_id = grant.creator_user_id
        access.revoked_at = None
    grant.claims_count += 1
    if join:
        await _join_trip_member(repo, tenant_id, grant.trip_id, user_id, grant.creator_user_id)
    claimant = await ensure_user_person(repo, tenant_id, user_id)
    owner = await ensure_user_person(repo, tenant_id, grant.creator_user_id)
    trip_entity = await _trip_entity(repo, tenant_id, trip)
    await _relationship(
        repo,
        tenant_id,
        owner.graph_entity_id,
        claimant.graph_entity_id,
        "SHARED_WITH",
        context_entity_id=trip_entity.id,
        created_by_user_id=grant.creator_user_id,
    )
    if invitation is None:
        invitation = (
            await repo.session.execute(
                select(Invitation)
                .where(
                    Invitation.tenant_id == tenant_id,
                    Invitation.share_grant_id == grant.id,
                    Invitation.status.in_(("pending", "opened")),
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
    if invitation is not None:
        invitation.status = "claimed"
        invitation.claimed_at = _now()
        invitation.accepted_at = _now()
        invitation.claimed_by_user_id = user_id
    await _event(
        repo,
        tenant_id,
        "TRIP_SHARE_CLAIMED",
        "trip",
        trip.id,
        actor_user_id=user_id,
        payload={"source_share_grant_id": str(grant.id), "permission_set": grant.permission_set},
        idempotency_key=f"share:{grant.id}:claim:{user_id}",
    )
    await repo.session.flush()
    return {
        "trip_id": trip.id,
        "access_id": access.id,
        "permission_set": dict(access.permission_set),
        "already_claimed": False,
        "joined": join,
    }


async def claim_invitation(repo, tenant_id: UUID, user_id: UUID, invitation_id: UUID):
    person = await ensure_user_person(repo, tenant_id, user_id)
    invitation = (
        await repo.session.execute(
            select(Invitation)
            .where(
                Invitation.tenant_id == tenant_id,
                Invitation.id == invitation_id,
                Invitation.person_id == person.id,
                Invitation.status.in_(("pending", "opened")),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if invitation is None:
        raise ShareUnavailable("invitation unavailable")
    grant = (
        await repo.session.execute(
            select(ShareGrant)
            .where(
                ShareGrant.tenant_id == tenant_id,
                ShareGrant.id == invitation.share_grant_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if (
        grant is None
        or grant.revoked_at is not None
        or grant.status != "active"
        or (grant.expires_at is not None and grant.expires_at <= _now())
    ):
        raise ShareUnavailable("invitation unavailable")
    return await _claim_grant(
        repo,
        tenant_id,
        user_id,
        grant,
        recipient_binding=invitation.recipient_binding,
        binding_is_hashed=True,
        invitation=invitation,
    )


async def recipient_shares(repo, tenant_id: UUID, user_id: UUID):
    person = await ensure_user_person(repo, tenant_id, user_id)
    pending = []
    for invitation in (
        await repo.session.execute(
            select(Invitation)
            .where(
                Invitation.tenant_id == tenant_id,
                Invitation.person_id == person.id,
                Invitation.status.in_(("pending", "opened")),
            )
            .order_by(Invitation.created_at.desc())
        )
    ).scalars():
        grant = await repo.session.get(ShareGrant, invitation.share_grant_id)
        if (
            grant is None
            or grant.revoked_at is not None
            or (grant.expires_at is not None and grant.expires_at <= _now())
        ):
            continue
        trip = await repo.get_trip(tenant_id, grant.trip_id)
        owner = await repo.get_user(tenant_id, grant.creator_user_id)
        if trip and owner:
            pending.append(
                {
                    "invitation_id": invitation.id,
                    "trip_id": trip.id,
                    "trip_name": trip.name,
                    "destination": trip.destination,
                    "owner_label": owner.display_name,
                    "permission_set": dict(grant.permission_set),
                    "expires_at": grant.expires_at,
                }
            )
    return {"pending": pending, "shared": await list_shared_trips(repo, tenant_id, user_id)}


async def revoke_share(repo, tenant_id: UUID, owner_user_id: UUID, token: str):
    grant = await _resolve_share(repo, token, tenant_id=tenant_id, lock=True, allow_exhausted=True)
    if grant.creator_user_id != owner_user_id:
        raise TenantScopeError("share is not managed by this user")
    return await revoke_share_by_id(repo, tenant_id, owner_user_id, grant.trip_id, grant.id)


async def revoke_share_by_id(repo, tenant_id, owner_user_id, trip_id, grant_id):
    grant = await repo.session.scalar(
        select(ShareGrant)
        .where(
            ShareGrant.tenant_id == tenant_id,
            ShareGrant.trip_id == trip_id,
            ShareGrant.id == grant_id,
            ShareGrant.creator_user_id == owner_user_id,
        )
        .with_for_update()
    )
    if grant is None:
        raise TenantScopeError("share is not managed by this user")
    if grant.revoked_at is not None:
        return {"revoked": True}
    grant.revoked_at = _now()
    grant.status = "revoked"
    for invitation in (
        await repo.session.execute(
            select(Invitation).where(
                Invitation.tenant_id == tenant_id,
                Invitation.share_grant_id == grant.id,
                Invitation.status.in_(("pending", "opened")),
            )
        )
    ).scalars():
        invitation.status = "revoked"
    for access in (
        await repo.session.execute(
            select(TripAccess).where(
                TripAccess.tenant_id == tenant_id,
                TripAccess.source_share_grant_id == grant.id,
                TripAccess.revoked_at.is_(None),
            )
        )
    ).scalars():
        access.revoked_at = _now()
        for session in (
            await repo.session.execute(
                select(TripAccessSession).where(
                    TripAccessSession.tenant_id == tenant_id,
                    TripAccessSession.access_id == access.id,
                    TripAccessSession.revoked_at.is_(None),
                )
            )
        ).scalars():
            session.revoked_at = _now()
    await _event(
        repo,
        tenant_id,
        "TRIP_SHARE_REVOKED",
        "trip",
        grant.trip_id,
        actor_user_id=owner_user_id,
        payload={"share_grant_id": str(grant.id)},
        idempotency_key=f"share:{grant.id}:revoked",
    )
    return {"revoked": True}


async def list_trip_access(repo, tenant_id: UUID, owner_user_id: UUID, trip_id: UUID):
    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None or trip.owner_user_id != owner_user_id:
        raise TenantScopeError("trip is not available")
    rows = (
        (
            await repo.session.execute(
                select(
                    TripAccess,
                )
                .where(TripAccess.tenant_id == tenant_id, TripAccess.trip_id == trip_id)
                .order_by(TripAccess.created_at)
            )
        )
        .scalars()
        .all()
    )
    result = []
    for row in rows:
        user = await repo.get_user(tenant_id, row.user_id)
        result.append(
            {
                "user_id": row.user_id,
                "display_name": user.display_name if user else None,
                "permission_set": dict(row.permission_set),
                "revoked_at": row.revoked_at,
                "source_share_grant_id": row.source_share_grant_id,
            }
        )
    return result


async def revoke_access(repo, tenant_id: UUID, owner_user_id: UUID, trip_id: UUID, user_id: UUID):
    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None or trip.owner_user_id != owner_user_id:
        raise TenantScopeError("trip is not available")
    row = (
        await repo.session.execute(
            select(TripAccess)
            .where(
                TripAccess.tenant_id == tenant_id,
                TripAccess.trip_id == trip_id,
                TripAccess.user_id == user_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        raise TenantScopeError("trip access is not available")
    row.revoked_at = _now()
    for session in (
        await repo.session.execute(
            select(TripAccessSession).where(
                TripAccessSession.tenant_id == tenant_id,
                TripAccessSession.access_id == row.id,
                TripAccessSession.revoked_at.is_(None),
            )
        )
    ).scalars():
        session.revoked_at = _now()
    await _event(
        repo,
        tenant_id,
        "TRIP_ACCESS_REVOKED",
        "trip",
        trip_id,
        actor_user_id=owner_user_id,
        payload={"user_id": str(user_id)},
        idempotency_key=f"access:{row.id}:revoked",
    )
    await repo.session.flush()
    return {"revoked": True, "user_id": user_id}


async def trip_access(repo, tenant_id: UUID, user_id: UUID, trip_id: UUID, *, required="view"):
    """The shared authorization decision for itinerary reads, queries, and writes."""

    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None:
        raise TenantScopeError("trip is not available")
    if await repo.get_user(tenant_id, user_id) is None:
        raise TenantScopeError("user is not in tenant scope")
    if trip.owner_user_id == user_id:
        return {
            "trip": trip,
            "mode": "owner",
            "access_id": None,
            "permission_set": {"view": True, "edit": True},
        }
    member = (
        await repo.session.execute(
            select(TripMember).where(
                TripMember.tenant_id == tenant_id,
                TripMember.trip_id == trip_id,
                TripMember.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    access = (
        await repo.session.execute(
            select(TripAccess).where(
                TripAccess.tenant_id == tenant_id,
                TripAccess.trip_id == trip_id,
                TripAccess.user_id == user_id,
                TripAccess.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if (
        member is not None
        and required == "view"
        and (access is None or not access.permission_set.get("view"))
    ):
        if access is None:
            prior_access = await repo.session.scalar(
                select(TripAccess.id)
                .where(
                    TripAccess.tenant_id == tenant_id,
                    TripAccess.trip_id == trip_id,
                    TripAccess.user_id == user_id,
                )
                .limit(1)
            )
            direct_membership = await repo.session.scalar(
                select(ContextMembership.id)
                .join(
                    UserPersonLink,
                    (UserPersonLink.tenant_id == ContextMembership.tenant_id)
                    & (UserPersonLink.person_id == ContextMembership.person_id),
                )
                .where(
                    ContextMembership.tenant_id == tenant_id,
                    ContextMembership.space_id == trip.shared_space_id,
                    ContextMembership.status == "active",
                    UserPersonLink.user_id == user_id,
                )
                .limit(1)
            )
            if prior_access is not None and direct_membership is None:
                raise TenantScopeError("trip access is not available")
        return {
            "trip": trip,
            "mode": "member",
            "access_id": None,
            "permission_set": {"view": True},
        }
    if access is None or not access.permission_set.get(required):
        raise TenantScopeError("trip access is not available")
    return {
        "trip": trip,
        "mode": "edit"
        if access.permission_set.get("edit")
        else "member"
        if member is not None
        else "view",
        "access_id": access.id,
        "permission_set": dict(access.permission_set),
    }


async def create_access_session(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    *,
    mode: str = "view",
    expires_in: timedelta | None = timedelta(days=30),
):
    if mode not in {"view", "edit"}:
        raise ValueError("session mode must be view or edit")
    if expires_in is not None and (expires_in <= timedelta(0) or expires_in > timedelta(days=90)):
        raise ValueError("session expiration must be between one second and 90 days")
    decision = await trip_access(repo, tenant_id, user_id, trip_id, required=mode)
    token = secrets.token_urlsafe(32)
    session = TripAccessSession(
        id=uuid4(),
        tenant_id=tenant_id,
        trip_id=trip_id,
        user_id=user_id,
        access_id=decision["access_id"],
        access_mode=mode,
        token_hash=_token_hash(token),
        expires_at=_now() + expires_in if expires_in is not None else None,
    )
    repo.session.add(session)
    await repo.session.flush()
    return {
        "token": token,
        "session_id": session.id,
        "expires_at": session.expires_at,
        "mode": mode,
    }


async def resolve_access_session(repo, token: str, *, required="view"):
    if "." in token:
        token = token.rsplit(".", 1)[1]
    if not token or len(token) > 100:
        raise TenantScopeError("session unavailable")
    session = (
        await repo.session.execute(
            select(TripAccessSession).where(
                TripAccessSession.token_hash == _token_hash(token),
                TripAccessSession.revoked_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if session is None or (session.expires_at is not None and session.expires_at <= _now()):
        raise TenantScopeError("session unavailable")
    if required == "edit" and session.access_mode != "edit":
        raise TenantScopeError("session is view-only")
    decision = await trip_access(
        repo, session.tenant_id, session.user_id, session.trip_id, required=required
    )
    if decision["access_id"] != session.access_id:
        raise TenantScopeError("session unavailable")
    session.last_used_at = _now()
    return {
        "scope": (session.tenant_id, session.user_id, session.trip_id),
        "mode": "owner"
        if decision["mode"] == "owner" and session.access_mode == "edit"
        else session.access_mode,
        "access_id": decision["access_id"],
        "session_id": session.id,
    }


async def list_shared_trips(repo, tenant_id: UUID, user_id: UUID):
    rows = (
        await repo.session.execute(
            select(TripAccess)
            .where(
                TripAccess.tenant_id == tenant_id,
                TripAccess.user_id == user_id,
                TripAccess.revoked_at.is_(None),
            )
            .order_by(TripAccess.created_at.desc())
        )
    ).scalars()
    result = []
    for access in rows:
        trip = await repo.get_trip(tenant_id, access.trip_id)
        if trip is None:
            continue
        owner = await repo.get_user(tenant_id, trip.owner_user_id)
        result.append(
            {
                "trip_id": trip.id,
                "name": trip.name,
                "destination": trip.destination,
                "starts_on": trip.starts_on,
                "ends_on": trip.ends_on,
                "owner_user_id": trip.owner_user_id,
                "owner_label": owner.display_name if owner else None,
                "access_id": access.id,
                "access_mode": "edit" if access.permission_set.get("edit") else "view",
                "shared_at": access.created_at,
            }
        )
    return result


async def can_view_trip(repo, tenant_id: UUID, user_id: UUID, trip_id: UUID) -> bool:
    try:
        await trip_access(repo, tenant_id, user_id, trip_id)
    except TenantScopeError:
        return False
    return True


async def can_edit_trip(repo, tenant_id: UUID, user_id: UUID, trip_id: UUID) -> bool:
    try:
        await trip_access(repo, tenant_id, user_id, trip_id, required="edit")
    except TenantScopeError:
        return False
    return True


async def save_trip(repo, tenant_id: UUID, user_id: UUID, trip_id: UUID):
    decision = await trip_access(repo, tenant_id, user_id, trip_id)
    access = (
        await repo.session.execute(
            select(TripAccess)
            .where(
                TripAccess.tenant_id == tenant_id,
                TripAccess.trip_id == trip_id,
                TripAccess.user_id == user_id,
                TripAccess.revoked_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if decision["mode"] != "owner" and (access is None or not access.permission_set.get("save")):
        raise TenantScopeError("saving this trip is not permitted")
    row, inserted = await repo._insert_idempotent(
        TripSave,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "trip_id": trip_id,
            "user_id": user_id,
            "source_share_grant_id": access.source_share_grant_id if access else None,
        },
        ("tenant_id", "trip_id", "user_id"),
    )
    if inserted:
        await _event(
            repo,
            tenant_id,
            "TRIP_SAVED",
            "trip",
            trip_id,
            actor_user_id=user_id,
            payload={
                "source_share_grant_id": str(access.source_share_grant_id) if access else None
            },
            idempotency_key=f"save:{row.id}",
        )
    return {"saved": True, "already_saved": not inserted, "trip_id": trip_id}


async def join_trip(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    token: str,
    *,
    recipient_binding: str | None = None,
):
    grant = await _resolve_share(repo, token, tenant_id=tenant_id, allow_exhausted=True)
    if grant.trip_id != trip_id:
        raise ShareUnavailable("invitation unavailable")
    return await claim_share(
        repo,
        tenant_id,
        user_id,
        token,
        recipient_binding=recipient_binding,
        join=True,
    )


async def add_trip_person(
    repo,
    tenant_id: UUID,
    owner_user_id: UUID,
    trip_id: UUID,
    person_id: UUID,
    *,
    role: str = "traveler",
):
    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None or trip.owner_user_id != owner_user_id:
        raise TenantScopeError("trip is not available")
    person = (
        await repo.session.execute(
            select(Person).where(Person.tenant_id == tenant_id, Person.id == person_id)
        )
    ).scalar_one_or_none()
    if person is None:
        raise TenantScopeError("person is not in tenant scope")
    row, inserted = await repo._insert_idempotent(
        TripPerson,
        {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "trip_id": trip_id,
            "person_id": person_id,
            "role": role,
            "source": "manual",
        },
        ("tenant_id", "trip_id", "person_id"),
    )
    if inserted:
        await _event(
            repo,
            tenant_id,
            "TRIP_PERSON_ADDED",
            "trip",
            trip_id,
            actor_user_id=owner_user_id,
            payload={"person_id": str(person_id), "role": role},
            idempotency_key=f"trip-person:{row.id}:added",
        )
    return {
        "trip_id": trip_id,
        "person_id": person_id,
        "role": row.role,
        "already_added": not inserted,
    }


async def copy_trip(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    *,
    name: str | None = None,
    request_id: UUID,
    starts_on: date | None = None,
    ends_on: date | None = None,
    base_area: str | None = None,
    pace: str | None = None,
):
    """Copy a permitted trip into a new owner-scoped itinerary."""

    decision = await trip_access(repo, tenant_id, user_id, trip_id)
    trip = decision["trip"]
    await repo.session.refresh(trip, with_for_update=True)
    personalization_values = (starts_on, ends_on, base_area, pace)
    if any(value is not None for value in personalization_values) and not all(
        value is not None for value in personalization_values
    ):
        raise ValueError("Provide travel dates, a base area, and a pace together.")
    if pace is not None and pace not in {"relaxed", "balanced", "full"}:
        raise ValueError("Choose a relaxed, balanced, or full pace.")
    if base_area is not None:
        base_area = " ".join(base_area.split())
        if not base_area:
            raise ValueError("Enter a base area for the trip.")
    requested_dates = starts_on is not None
    starts_on = starts_on or trip.starts_on
    ends_on = ends_on or trip.ends_on
    if ends_on < starts_on:
        raise ValueError("The trip end date must be on or after the start date.")
    if requested_dates and ends_on - starts_on != trip.ends_on - trip.starts_on:
        raise ValueError("Choose travel dates with the same trip length as the shared itinerary.")
    personalization = (
        {
            "starts_on": starts_on.isoformat(),
            "ends_on": ends_on.isoformat(),
            "base_area": base_area,
            "pace": pace,
        }
        if all(value is not None for value in personalization_values)
        else None
    )
    personalization_digest = (
        hashlib.sha256(
            json.dumps(personalization, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if personalization is not None
        else None
    )
    access = (
        await repo.session.execute(
            select(TripAccess)
            .where(
                TripAccess.tenant_id == tenant_id,
                TripAccess.trip_id == trip_id,
                TripAccess.user_id == user_id,
                TripAccess.revoked_at.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if decision["mode"] != "owner" and (access is None or not access.permission_set.get("copy")):
        raise TenantScopeError("copying this trip is not permitted")
    copy_key = f"trip-copy:{user_id}:{trip_id}:{request_id}"
    previous = (
        await repo.session.execute(
            select(DomainEvent).where(
                DomainEvent.tenant_id == tenant_id,
                DomainEvent.idempotency_key == copy_key,
            )
        )
    ).scalar_one_or_none()
    if previous is not None:
        payload = previous.payload or {}
        if (
            payload.get("requested_name") != name
            or payload.get("personalization_digest") != personalization_digest
        ):
            raise ValueError("A copy request ID was reused with different details.")
        return {
            "trip_id": previous.aggregate_id,
            "parent_trip_id": trip_id,
            "copied": True,
            "already_copied": True,
        }
    if decision["mode"] != "owner" and access is not None and not access.permission_set.get("copy"):
        raise TenantScopeError("copying this trip is not permitted")
    copied = await repo.create_trip(
        tenant_id,
        owner_user_id=user_id,
        name=(name or f"{trip.name} copy")[:200],
        destination=trip.destination,
        starts_on=starts_on,
        ends_on=ends_on,
        timezone=trip.timezone,
        status=TripStatus.PLANNED if personalization is not None else trip.status,
    )
    lineage = TripLineage(
        id=uuid4(),
        tenant_id=tenant_id,
        parent_trip_id=trip_id,
        child_trip_id=copied.id,
        copied_by_user_id=user_id,
    )
    repo.session.add(lineage)
    shared = access is not None
    travelers = list(
        (
            await repo.session.execute(
                select(TripTraveler).where(
                    TripTraveler.tenant_id == tenant_id, TripTraveler.trip_id == trip_id
                )
            )
        ).scalars()
    )
    traveler_ids: dict[UUID, UUID] = {}
    for source in travelers if not shared else []:
        target_id = uuid4()
        traveler_ids[source.id] = target_id
        repo.session.add(
            TripTraveler(
                id=target_id,
                tenant_id=tenant_id,
                trip_id=copied.id,
                display_name=source.display_name,
                normalized_name=source.normalized_name,
                metadata_json=dict(source.metadata_json),
            )
        )
    items = list(
        (
            await repo.session.execute(
                select(TripItem).where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
            )
        ).scalars()
    )
    item_ids: dict[UUID, UUID] = {}
    copied_items = []
    for source in items:
        target_id = uuid4()
        item_ids[source.id] = target_id
        target = TripItem(
            id=target_id,
            tenant_id=tenant_id,
            trip_id=copied.id,
            kind=source.kind,
            title=source.title,
            starts_at=source.starts_at,
            ends_at=source.ends_at,
            timezone=source.timezone,
            location=source.location,
            provider=source.provider,
            external_id=None if shared else source.external_id,
            confirmation_code=None if shared else source.confirmation_code,
            metadata_json=(
                {
                    key: value
                    for key, value in (source.metadata_json or {}).items()
                    if key in SHARED_COPY_PLAN_METADATA
                }
                if shared
                else dict(source.metadata_json or {})
            ),
        )
        repo.session.add(target)
        copied_items.append((source, target))
    moved_items = 0
    unscheduled_ideas = 0
    if personalization is not None:
        from vayca_agent.services.plans import _shift_row_to_day

        for source, target in copied_items:
            metadata = source.metadata_json or {}
            status = metadata.get("plan_status", "imported")
            if source.starts_at is None:
                continue
            try:
                zone = ZoneInfo(source.timezone or trip.timezone)
            except (KeyError, ValueError) as exc:
                raise ValueError("A copied plan has an unsupported timezone.") from exc
            source_day = source.starts_at.astimezone(zone).date()
            end_day = (
                source.ends_at.astimezone(zone).date() if source.ends_at is not None else source_day
            )
            kind = getattr(source.kind, "value", source.kind)
            fixed = (
                kind == "flight"
                or metadata.get("plan_managed") is not True
                or status not in {"planned", "idea"}
            )
            if (
                fixed
                and status != "cancelled"
                and (not starts_on <= source_day <= ends_on or not starts_on <= end_day <= ends_on)
            ):
                raise ValueError(
                    "These dates would leave a flight, booking, or imported plan outside the trip. "
                    "Choose dates that contain those fixed plans."
                )
            if not fixed and status == "planned":
                if not trip.starts_on <= source_day <= trip.ends_on:
                    raise ValueError("A flexible plan falls outside the shared trip dates.")
                target_day = starts_on + (source_day - trip.starts_on)
                _shift_row_to_day(target, target_day, trip.timezone)
                target_zone = ZoneInfo(target.timezone or copied.timezone)
                target_end_day = (
                    target.ends_at.astimezone(target_zone).date()
                    if target.ends_at is not None
                    else target.starts_at.astimezone(target_zone).date()
                )
                if not starts_on <= target_end_day <= ends_on:
                    raise ValueError("A flexible plan would fall outside your new trip dates.")
                if type((target.metadata_json or {}).get("plan_order")) is int:
                    target.metadata_json = {
                        **(target.metadata_json or {}),
                        "plan_order_date": target_day.isoformat(),
                    }
                moved_items += int(target.starts_at != source.starts_at)

        activity_limit = {"relaxed": 2, "balanced": 4, "full": 6}[pace]
        by_day: dict[date, list[TripItem]] = {}
        for _, target in copied_items:
            metadata = target.metadata_json or {}
            if (
                getattr(target.kind, "value", target.kind) == "activity"
                and metadata.get("plan_managed") is True
                and metadata.get("plan_status") == "planned"
                and target.starts_at is not None
            ):
                day = target.starts_at.astimezone(
                    ZoneInfo(target.timezone or copied.timezone)
                ).date()
                by_day.setdefault(day, []).append(target)
        for rows in by_day.values():
            rows.sort(
                key=lambda row: (
                    (row.metadata_json or {}).get("plan_order", 2**31),
                    row.starts_at,
                    str(row.id),
                )
            )
            for target in rows[activity_limit:]:
                target.starts_at = None
                target.ends_at = None
                target.metadata_json = {
                    **(target.metadata_json or {}),
                    "plan_status": "idea",
                }
                target.metadata_json.pop("plan_order", None)
                target.metadata_json.pop("plan_order_date", None)
                unscheduled_ideas += 1

        from vayca_agent.domain.context import ContextFact, ContextProvenance
        from vayca_agent.services.shared_context import add_context_fact

        actor = await ensure_user_person(repo, tenant_id, user_id)
        for kind, text in (
            ("pace", f"Plan this trip at a {pace} pace."),
            (
                "activity",
                f"Use {base_area} as this trip's base area and "
                "prefer nearby activities when practical.",
            ),
        ):
            await add_context_fact(
                repo,
                tenant_id,
                user_id,
                ContextFact(
                    tenant_id=tenant_id,
                    owner_person_id=actor.id,
                    subject_id=actor.id,
                    kind=kind,
                    value={"text": text},
                    space_id=copied.shared_space_id,
                    visibility="private",
                    provenance=ContextProvenance(
                        source_type="user_explicit",
                        source_id=f"make-mine:{request_id}:{kind}",
                        source_person_id=actor.id,
                        source_space_id=copied.shared_space_id,
                    ),
                ),
            )

        from vayca_agent.services.plan_conversation import planning_state

        planning = planning_state(
            copied.id,
            f"Plan this trip around {base_area} at a {pace} pace",
            copied.destination,
            copied.starts_on,
            copied.ends_on,
        )
        await repo.create_conversation(
            tenant_id,
            owner_user_id=user_id,
            provider="vayca-web",
            channel=Channel.WEB,
            subject=f"{copied.destination or copied.name} itinerary",
            metadata={
                "active_trip_id": str(copied.id),
                "itinerary_question": planning,
            },
        )
    assignments = list(
        (
            await repo.session.execute(
                select(TripItemTraveler).where(
                    TripItemTraveler.tenant_id == tenant_id,
                    TripItemTraveler.trip_id == trip_id,
                )
            )
        ).scalars()
    )
    for source in assignments:
        if source.trip_item_id in item_ids and source.traveler_id in traveler_ids:
            repo.session.add(
                TripItemTraveler(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    trip_id=copied.id,
                    trip_item_id=item_ids[source.trip_item_id],
                    traveler_id=traveler_ids[source.traveler_id],
                    role=source.role,
                    metadata_json=dict(source.metadata_json),
                )
            )
    dependencies = list(
        (
            await repo.session.execute(
                select(TripDependency).where(
                    TripDependency.tenant_id == tenant_id, TripDependency.trip_id == trip_id
                )
            )
        ).scalars()
    )
    for source in dependencies:
        if source.source_item_id in item_ids and source.target_item_id in item_ids:
            repo.session.add(
                TripDependency(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    trip_id=copied.id,
                    source_item_id=item_ids[source.source_item_id],
                    target_item_id=item_ids[source.target_item_id],
                    relationship=source.relationship,
                    buffer_minutes=source.buffer_minutes,
                )
            )
    await _event(
        repo,
        tenant_id,
        "TRIP_COPIED",
        "trip",
        copied.id,
        actor_user_id=user_id,
        payload={
            "parent_trip_id": str(trip_id),
            "requested_name": name,
            "personalization_digest": personalization_digest,
        },
        idempotency_key=(
            f"trip-copy:{user_id}:{trip_id}:{request_id}"
            if request_id is not None
            else f"trip:{copied.id}:copied"
        ),
    )
    await repo.session.flush()
    return {
        "trip_id": copied.id,
        "parent_trip_id": trip_id,
        "copied": True,
        "already_copied": False,
        "adaptation": {
            "starts_on": starts_on,
            "ends_on": ends_on,
            "pace": pace,
            "base_area": base_area,
            "shifted_plans": moved_items,
            "saved_ideas": unscheduled_ideas,
        }
        if personalization is not None
        else None,
    }


async def request_friendship(
    repo,
    tenant_id: UUID,
    sender_user_id: UUID,
    recipient_person_id: UUID,
    *,
    source_trip_id: UUID | None = None,
    source_share_grant_id: UUID | None = None,
):
    sender = await ensure_user_person(repo, tenant_id, sender_user_id)
    recipient = (
        await repo.session.execute(
            select(Person).where(Person.tenant_id == tenant_id, Person.id == recipient_person_id)
        )
    ).scalar_one_or_none()
    if recipient is None:
        raise TenantScopeError("person is not in tenant scope")
    if sender.id == recipient.id:
        raise ShareConflict("cannot send a friend request to yourself")
    existing = (
        await repo.session.execute(
            select(FriendRequest)
            .where(
                FriendRequest.tenant_id == tenant_id,
                FriendRequest.sender_person_id == sender.id,
                FriendRequest.recipient_person_id == recipient.id,
                FriendRequest.status == "pending",
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if existing is not None:
        return {"request_id": existing.id, "already_requested": True, "status": existing.status}
    reverse = (
        await repo.session.execute(
            select(FriendRequest)
            .where(
                FriendRequest.tenant_id == tenant_id,
                FriendRequest.sender_person_id == recipient.id,
                FriendRequest.recipient_person_id == sender.id,
                FriendRequest.status == "pending",
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if reverse is not None:
        raise ShareConflict("a friend request already awaits your response")
    row = FriendRequest(
        id=uuid4(),
        tenant_id=tenant_id,
        sender_person_id=sender.id,
        recipient_person_id=recipient.id,
        source_trip_id=source_trip_id,
        source_share_grant_id=source_share_grant_id,
    )
    repo.session.add(row)
    await _event(
        repo,
        tenant_id,
        "FRIEND_REQUEST_CREATED",
        "friend_request",
        row.id,
        actor_user_id=sender_user_id,
        payload={"recipient_person_id": str(recipient.id)},
        idempotency_key=f"friend-request:{row.id}:created",
    )
    await repo.session.flush()
    return {"request_id": row.id, "already_requested": False, "status": row.status}


async def decide_friend_request(
    repo, tenant_id: UUID, user_id: UUID, request_id: UUID, *, accept: bool
):
    recipient = await ensure_user_person(repo, tenant_id, user_id)
    row = (
        await repo.session.execute(
            select(FriendRequest)
            .where(
                FriendRequest.tenant_id == tenant_id,
                FriendRequest.id == request_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None or row.recipient_person_id != recipient.id or row.status != "pending":
        raise TenantScopeError("friend request is not available")
    row.status = "accepted" if accept else "declined"
    if accept:
        row.accepted_at = _now()
        sender = (
            await repo.session.execute(
                select(Person).where(
                    Person.tenant_id == tenant_id, Person.id == row.sender_person_id
                )
            )
        ).scalar_one_or_none()
        if sender is None:
            raise TenantScopeError("friend request sender is not in tenant scope")
        await _relationship(
            repo,
            tenant_id,
            sender.graph_entity_id,
            recipient.graph_entity_id,
            "FRIEND_OF",
            created_by_user_id=user_id,
            symmetric=True,
        )
        await _relationship(
            repo,
            tenant_id,
            recipient.graph_entity_id,
            sender.graph_entity_id,
            "FRIEND_OF",
            created_by_user_id=user_id,
            symmetric=True,
        )
    else:
        row.declined_at = _now()
    await _event(
        repo,
        tenant_id,
        "FRIEND_REQUEST_ACCEPTED" if accept else "FRIEND_REQUEST_DECLINED",
        "friend_request",
        row.id,
        actor_user_id=user_id,
        idempotency_key=f"friend-request:{row.id}:{row.status}",
    )
    return {"request_id": row.id, "status": row.status}


async def friend_visit_counts(repo, tenant_id: UUID, user_id: UUID, place_ids: set[UUID]):
    """Count accepted friends with explicitly shared post-trip visits per canonical place."""
    if not place_ids:
        return {}
    requester = aliased(Person)
    friend = aliased(Person)
    friend_user_ids = set(
        (
            await repo.session.execute(
                select(friend.linked_user_id)
                .select_from(FriendRequest)
                .join(
                    requester,
                    and_(
                        requester.tenant_id == tenant_id,
                        requester.linked_user_id == user_id,
                    ),
                )
                .join(
                    friend,
                    and_(
                        friend.tenant_id == tenant_id,
                        friend.linked_user_id.is_not(None),
                        or_(
                            and_(
                                FriendRequest.sender_person_id == requester.id,
                                FriendRequest.recipient_person_id == friend.id,
                            ),
                            and_(
                                FriendRequest.recipient_person_id == requester.id,
                                FriendRequest.sender_person_id == friend.id,
                            ),
                        ),
                    ),
                )
                .where(
                    FriendRequest.tenant_id == tenant_id,
                    FriendRequest.status == "accepted",
                    friend.linked_user_id != user_id,
                )
            )
        ).scalars()
    )
    if not friend_user_ids:
        return {}
    events = await repo.session.execute(
        select(DomainEvent.aggregate_id, DomainEvent.actor_user_id, DomainEvent.payload)
        .join(
            PlaceRecord,
            and_(
                PlaceRecord.tenant_id == DomainEvent.tenant_id,
                PlaceRecord.id == DomainEvent.aggregate_id,
            ),
        )
        .where(
            DomainEvent.tenant_id == tenant_id,
            DomainEvent.actor_user_id.in_(friend_user_ids),
            DomainEvent.event_type == "places.interaction",
            DomainEvent.aggregate_type == "place",
            DomainEvent.aggregate_id.in_(place_ids),
            DomainEvent.payload["event_type"].as_string() == "visited",
            DomainEvent.payload["visibility"].as_string() == "friends",
            DomainEvent.payload["context"]["source"].as_string() == "post_trip_feedback",
        )
    )
    event_rows = []
    item_ids = set()
    trip_ids = set()
    for place_id, actor_user_id, payload in events:
        context = (payload or {}).get("context") or {}
        try:
            item_id = UUID(str(context.get("trip_item_id")))
            trip_id = UUID(str((payload or {}).get("trip_id")))
        except (TypeError, ValueError):
            continue
        event_rows.append((place_id, actor_user_id, item_id, trip_id))
        item_ids.add(item_id)
        trip_ids.add(trip_id)
    if not event_rows:
        return {}
    completed_items = {
        (item.trip_id, item.id): (item, owner_id)
        for item, owner_id in (
            await repo.session.execute(
                select(TripItem, Trip.owner_user_id)
                .join(
                    Trip,
                    and_(Trip.tenant_id == TripItem.tenant_id, Trip.id == TripItem.trip_id),
                )
                .where(
                    TripItem.tenant_id == tenant_id,
                    TripItem.id.in_(item_ids),
                    TripItem.trip_id.in_(trip_ids),
                    Trip.owner_user_id.in_(friend_user_ids),
                    Trip.status == TripStatus.COMPLETED,
                )
            )
        ).all()
    }
    actors_by_place: dict[UUID, set[UUID]] = {}
    for place_id, actor_user_id, item_id, trip_id in event_rows:
        record = completed_items.get((trip_id, item_id))
        if record is None or actor_user_id is None or place_id is None:
            continue
        item, owner_id = record
        metadata = item.metadata_json or {}
        reference = metadata.get("canonical_place_id") or metadata.get("place_id")
        try:
            reference_id = UUID(str(reference))
        except (TypeError, ValueError):
            continue
        if (
            actor_user_id not in friend_user_ids
            or actor_user_id != owner_id
            or item.kind.value == "flight"
            or metadata.get("plan_status", "imported") in {"cancelled", "idea"}
            or metadata.get("plan_visibility") == "hidden_duplicate"
            or item.starts_at is None
            or item.starts_at > _now()
            or reference_id != place_id
        ):
            continue
        actors_by_place.setdefault(place_id, set()).add(actor_user_id)
    return {place_id: len(actors) for place_id, actors in actors_by_place.items()}


async def ensure_signal_type(repo, tenant_id: UUID, key: str, *, name: str | None = None):
    return await _registry_row(
        repo,
        SignalType,
        tenant_id,
        key,
        name=name or key.replace("_", " ").title(),
    )


async def record_signal(
    repo,
    tenant_id: UUID,
    *,
    signal_type: str,
    actor_entity_id: UUID,
    target_entity_id: UUID,
    value_numeric: Any = None,
    trip_id: UUID | None = None,
    context_entity_id: UUID | None = None,
    dimension_id: UUID | None = None,
    source_person_id: UUID | None = None,
    explicit: bool = True,
    provenance: dict[str, Any] | None = None,
    properties: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
):
    signal_type_row = await ensure_signal_type(repo, tenant_id, signal_type)
    values = {
        "id": uuid4(),
        "tenant_id": tenant_id,
        "actor_entity_id": actor_entity_id,
        "signal_type_id": signal_type_row.id,
        "target_entity_id": target_entity_id,
        "trip_id": trip_id,
        "context_entity_id": context_entity_id,
        "dimension_id": dimension_id,
        "value_numeric": value_numeric,
        "explicit_or_inferred": "explicit" if explicit else "inferred",
        "source_person_id": source_person_id,
        "provenance_json": dict(provenance or {}),
        "properties_json": dict(properties or {}),
        "idempotency_key": idempotency_key,
    }
    if idempotency_key:
        row, _ = await repo._insert_idempotent(Signal, values, ("tenant_id", "idempotency_key"))
        return row
    row = Signal(**values)
    repo.session.add(row)
    await repo.session.flush()
    return row
