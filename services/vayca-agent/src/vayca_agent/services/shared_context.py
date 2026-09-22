"""Persistence adapter for the provider-independent shared-context compiler."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import or_, select

from vayca_agent.db.models import (
    ContextFactRecord,
    ContextGrantRecord,
    Person,
    Preference,
    SharedSpace,
    Trip,
    TripAccess,
    TripMember,
    UserPersonLink,
)
from vayca_agent.db.models import (
    ContextMembership as ContextMembershipRecord,
)
from vayca_agent.db.repositories import TenantScopeError
from vayca_agent.domain.context import (
    VALUE_TYPES,
    CompileContextRequest,
    CompiledContext,
    ContextCompiler,
    ContextFact,
    ContextGrant,
    ContextMembership,
)
from vayca_agent.services.social import _event, ensure_user_person, trip_access

_LEGACY_KIND_BY_KEY = {
    "dietary": "dietary",
    "dietary_restriction": "dietary",
    "dietary_preference": "dietary",
    "dietary_preferences": "dietary",
    "dietary_restrictions": "dietary",
    "cuisine": "cuisine",
    "preferred_cuisine": "cuisine",
    "cuisine_preference": "cuisine",
    "cuisine_preferences": "cuisine",
    "food_style": "cuisine",
    "food_preference": "cuisine",
    "food_preferences": "cuisine",
    "local_cuisine": "cuisine",
    "budget": "budget",
    "dinner_budget": "budget",
    "restaurant_budget": "budget",
    "activity": "activity",
    "activity_preference": "activity",
    "activity_preferences": "activity",
    "activity_style": "activity",
    "travel_interests": "activity",
    "pace": "pace",
    "pace_preference": "pace",
    "travel_pace": "pace",
    "flight_seat": "flight_seat",
    "seat_preference": "flight_seat",
    "flight_seat_preference": "flight_seat",
}
_BUDGET_TEXT = re.compile(
    r"^(?:(?P<currency>[A-Za-z]{3})\s*)?\$?\s*(?P<amount>[0-9]+(?:\.[0-9]+)?)\s*(?P<suffix>[A-Za-z]{3})?$"
)


def _fact_dto(row: ContextFactRecord) -> ContextFact:
    return ContextFact.model_validate(
        {
            "id": row.id,
            "tenant_id": row.tenant_id,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "owner_person_id": row.owner_person_id,
            "subject_id": row.subject_id,
            "kind": row.kind,
            "value": row.value_json,
            "strength": row.strength,
            "confidence": float(row.confidence) if row.confidence is not None else None,
            "space_id": row.space_id,
            "visibility": row.visibility,
            "provenance": row.provenance_json,
        }
    )


def _grant_dto(row: ContextGrantRecord) -> ContextGrant:
    return ContextGrant.model_validate(
        {
            "tenant_id": row.tenant_id,
            "fact_id": row.fact_id,
            "space_id": row.space_id,
            "allow_use": row.allow_use,
            "allow_disclosure": row.allow_disclosure,
            "active": row.active,
        }
    )


def _membership_dto(row: ContextMembershipRecord) -> ContextMembership:
    return ContextMembership.model_validate(
        {
            "tenant_id": row.tenant_id,
            "space_id": row.space_id,
            "person_id": row.person_id,
            "role": row.role,
            "status": row.status,
        }
    )


async def _linked_person(repo, tenant_id: UUID, user_id: UUID) -> Person:
    link = (
        await repo.session.execute(
            select(UserPersonLink)
            .where(
                UserPersonLink.tenant_id == tenant_id,
                UserPersonLink.user_id == user_id,
            )
            .order_by(UserPersonLink.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    if link is None:
        raise TenantScopeError("user has no established person identity")
    person = (
        await repo.session.execute(
            select(Person).where(
                Person.tenant_id == tenant_id,
                Person.id == link.person_id,
            )
        )
    ).scalar_one_or_none()
    if person is None:
        raise TenantScopeError("user person identity is incomplete")
    return person


async def _space(repo, tenant_id: UUID, space_id: UUID) -> SharedSpace:
    row = (
        await repo.session.execute(
            select(SharedSpace).where(
                SharedSpace.tenant_id == tenant_id,
                SharedSpace.id == space_id,
            )
        )
    ).scalar_one_or_none()
    if row is None or row.type != "trip" or row.visibility != "private":
        raise TenantScopeError("trip shared context is not initialized")
    return row


async def _trip_for_space(repo, tenant_id: UUID, space_id: UUID) -> Trip:
    trip = (
        await repo.session.execute(
            select(Trip).where(
                Trip.tenant_id == tenant_id,
                Trip.shared_space_id == space_id,
            )
        )
    ).scalar_one_or_none()
    if trip is None:
        raise TenantScopeError("shared context is not attached to a trip")
    return trip


async def _effective_memberships(
    repo,
    tenant_id: UUID,
    trip: Trip,
    space_id: UUID,
    membership_rows: Sequence[ContextMembershipRecord],
) -> list[ContextMembership]:
    """Project canonical trip authorization without mutating context lifecycle rows."""

    expected: dict[UUID, str] = {}
    owner = await _linked_person(repo, tenant_id, trip.owner_user_id)
    expected[owner.id] = "owner"
    member_rows = (
        (
            await repo.session.execute(
                select(TripMember).where(
                    TripMember.tenant_id == tenant_id,
                    TripMember.trip_id == trip.id,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in member_rows:
        person = await _linked_person(repo, tenant_id, row.user_id)
        expected[person.id] = "member"
    access_rows = (
        (
            await repo.session.execute(
                select(TripAccess).where(
                    TripAccess.tenant_id == tenant_id,
                    TripAccess.trip_id == trip.id,
                    TripAccess.revoked_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in access_rows:
        if not row.permission_set.get("view"):
            continue
        person = await _linked_person(repo, tenant_id, row.user_id)
        if person.id not in expected:
            expected[person.id] = "member" if row.permission_set.get("edit") else "viewer"
    role_order = {"owner": 0, "member": 1, "viewer": 2}
    effective = [
        ContextMembership(
            tenant_id=tenant_id,
            space_id=space_id,
            person_id=person_id,
            role=role,
            status="active",
        )
        for person_id, role in sorted(
            expected.items(), key=lambda item: (role_order[item[1]], str(item[0]))
        )
    ]
    active_ids = set(expected)
    effective.extend(
        _membership_dto(row)
        for row in membership_rows
        if row.status == "invited" and row.person_id not in active_ids
    )
    return effective


def _legacy_budget(value: Mapping[str, Any]) -> dict[str, Any] | None:
    amount = value.get("amount")
    currency = value.get("currency")
    if (
        isinstance(amount, (int, float))
        and not isinstance(amount, bool)
        and isinstance(currency, str)
    ):
        return {"amount": amount, "currency": currency.upper()}
    text = value.get("text")
    if not isinstance(text, str):
        return None
    match = _BUDGET_TEXT.fullmatch(text.strip())
    if match is None:
        return None
    currency = match.group("currency") or match.group("suffix")
    if currency is None:
        return None
    currency = currency.upper()
    return {"amount": float(match.group("amount")), "currency": currency}


def _bounded_note_projection(row: Preference) -> tuple[str, dict[str, str], str] | None:
    """Classify only a few exact memory phrases; never dump free-form notes."""

    key = str(row.preference_key).casefold()
    text = row.value.get("text") if isinstance(row.value, Mapping) else None
    if not key.startswith("note_") or not isinstance(text, str):
        return None
    normalized = " ".join(text.split()).casefold()
    if normalized in {"i am vegetarian", "i am vegan"}:
        return "dietary", {"text": normalized.removeprefix("i am ")}, "hard"
    match = re.fullmatch(r"i prefer ([a-z][a-z0-9 -]{0,48}) food", normalized)
    if match is not None:
        return "cuisine", {"text": match.group(1).strip()}, "strong"
    return None


def _legacy_fact(row: Preference, person_id: UUID) -> ContextFact | None:
    if row.source != "user_explicit":
        return None
    kind = _LEGACY_KIND_BY_KEY.get(str(row.preference_key).casefold())
    strength = "hard" if kind == "dietary" else "strong"
    if kind is None:
        projection = _bounded_note_projection(row)
        if projection is None:
            return None
        kind, value, strength = projection
    elif not isinstance(row.value, Mapping):
        return None
    elif kind == "budget":
        value = _legacy_budget(row.value)
    else:
        text = row.value.get("text")
        value = {"text": text} if isinstance(text, str) else None
    if value is None:
        return None
    try:
        return ContextFact.model_validate(
            {
                "id": row.id,
                "tenant_id": row.tenant_id,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
                "owner_person_id": person_id,
                "subject_id": person_id,
                "kind": kind,
                "value": value,
                "strength": strength,
                "confidence": 1.0,
                "space_id": None,
                "visibility": "private",
                "provenance": {
                    "source_type": "legacy_preference",
                    "source_id": str(row.id),
                    "source_person_id": person_id,
                    "source_space_id": None,
                },
            }
        )
    except ValidationError:
        return None


async def _legacy_preference_facts(
    repo,
    tenant_id: UUID,
    person_ids: Sequence[UUID],
) -> list[ContextFact]:
    if not person_ids:
        return []
    rows = (
        await repo.session.execute(
            select(Preference, UserPersonLink)
            .join(
                UserPersonLink,
                UserPersonLink.tenant_id == Preference.tenant_id,
            )
            .where(
                Preference.tenant_id == tenant_id,
                Preference.user_id == UserPersonLink.user_id,
                UserPersonLink.person_id.in_(list(person_ids)),
            )
        )
    ).all()
    facts = []
    for preference, link in rows:
        fact = _legacy_fact(preference, link.person_id)
        if fact is not None:
            facts.append(fact)
    return facts


async def compile_trip_context(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    trip_id: UUID,
    task: str,
    participant_ids: Sequence[UUID] | None = None,
    *,
    include_actor_private: bool = False,
) -> CompiledContext:
    """Authorize and compile context without creating or repairing any state."""

    trip = await repo.get_trip(tenant_id, trip_id)
    if trip is None:
        raise TenantScopeError("trip is not available")
    await trip_access(repo, tenant_id, user_id, trip_id, required="view")
    space_id = getattr(trip, "shared_space_id", None)
    if space_id is None:
        raise TenantScopeError("trip shared context is not initialized")
    await _space(repo, tenant_id, space_id)
    actor = await _linked_person(repo, tenant_id, user_id)
    membership_rows = (
        (
            await repo.session.execute(
                select(ContextMembershipRecord)
                .where(
                    ContextMembershipRecord.tenant_id == tenant_id,
                    ContextMembershipRecord.space_id == space_id,
                )
                .order_by(ContextMembershipRecord.person_id)
            )
        )
        .scalars()
        .all()
    )
    memberships = await _effective_memberships(repo, tenant_id, trip, space_id, membership_rows)
    relevant_person_ids = (
        set(participant_ids)
        if participant_ids is not None
        else {
            membership.person_id
            for membership in memberships
            if membership.status == "active" and membership.role != "viewer"
        }
    )
    grant_rows = (
        (
            await repo.session.execute(
                select(ContextGrantRecord).where(
                    ContextGrantRecord.tenant_id == tenant_id,
                    ContextGrantRecord.space_id == space_id,
                )
            )
        )
        .scalars()
        .all()
    )
    grant_fact_ids = {row.fact_id for row in grant_rows if row.active}
    fact_rows = (
        (
            await repo.session.execute(
                select(ContextFactRecord).where(
                    ContextFactRecord.tenant_id == tenant_id,
                    or_(
                        ContextFactRecord.space_id == space_id,
                        ContextFactRecord.space_id.is_(None)
                        & (
                            ContextFactRecord.owner_person_id.in_(list(relevant_person_ids))
                            | ContextFactRecord.id.in_(list(grant_fact_ids))
                        ),
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    facts = [_fact_dto(row) for row in fact_rows]
    existing_fact_ids = {fact.id for fact in facts}
    facts.extend(
        fact
        for fact in await _legacy_preference_facts(repo, tenant_id, list(relevant_person_ids))
        if fact.id not in existing_fact_ids
    )
    request = CompileContextRequest(
        tenant_id=tenant_id,
        actor_id=actor.id,
        shared_space_id=space_id,
        task=task,
        participant_ids=list(participant_ids) if participant_ids is not None else None,
        include_actor_private=include_actor_private,
    )
    return ContextCompiler().compile(
        request,
        memberships=memberships,
        facts=facts,
        grants=[_grant_dto(row) for row in grant_rows],
    )


def personalization_person_ids(compiled: CompiledContext) -> set[UUID]:
    """Return only person identities needed to label a safe context projection."""

    person_ids = {
        person_id
        for fact in compiled.relevant_facts
        for person_id in (fact.owner_person_id, fact.subject_id, fact.provenance.source_person_id)
        if person_id is not None
    }
    for fact in compiled.social_signals:
        if fact.kind != "trust":
            continue
        try:
            person_ids.add(UUID(str(fact.value["person_id"])))
        except (KeyError, TypeError, ValueError):
            continue
    return person_ids


def project_trip_personalization(
    compiled: CompiledContext,
    *,
    person_labels: Mapping[UUID, str] | None = None,
) -> dict[str, Any]:
    """Project actor-authorized context for a trip surface without raw provenance."""

    labels = person_labels or {}
    preferences = []
    for fact in compiled.relevant_facts:
        if fact.kind not in {"dietary", "cuisine", "budget", "activity", "pace"}:
            continue
        value = dict(fact.value)
        item: dict[str, Any] = {
            "kind": fact.kind,
            "strength": fact.strength,
            "confidence": fact.confidence,
        }
        if "text" in value:
            item["text"] = value["text"]
        if "amount" in value and "currency" in value:
            item.update({"amount": value["amount"], "currency": value["currency"]})
        if fact.visibility != "private":
            source = labels.get(fact.owner_person_id) or labels.get(
                fact.provenance.source_person_id
            )
            if source:
                item["from"] = source
        preferences.append(item)

    social = []
    for fact in compiled.social_signals:
        value = dict(fact.value)
        if fact.kind == "recommendation":
            item = {
                "type": "recommendation",
                "place_id": str(value.get("place_id")),
                "category": value.get("category"),
            }
            source = labels.get(fact.owner_person_id) or labels.get(
                fact.provenance.source_person_id
            )
            if source:
                item["recommended_by"] = source
            social.append(item)
        elif fact.kind == "trust":
            item = {"type": "trust", "category": value.get("category")}
            source = labels.get(fact.owner_person_id)
            target_id = None
            try:
                target_id = UUID(str(value["person_id"]))
            except (KeyError, TypeError, ValueError):
                pass
            if source:
                item["from"] = source
            if target_id is not None and (target := labels.get(target_id)):
                item["trusted_person"] = target
            social.append(item)

    return {
        "version": "context-v1",
        "preferences": preferences,
        "social": social,
        "conflicts": [conflict.model_dump(mode="json") for conflict in compiled.conflicts],
        "consensus": list(compiled.consensus),
    }


async def add_context_fact(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    fact: ContextFact | Mapping[str, Any],
) -> ContextFact:
    """Validate and persist one explicit fact under its author's identity."""

    validated = ContextFact.model_validate(fact)
    if validated.tenant_id != tenant_id:
        raise TenantScopeError("fact is not in tenant scope")
    actor = await ensure_user_person(repo, tenant_id, user_id)
    if validated.owner_person_id != actor.id:
        raise TenantScopeError("only the fact owner may write context")
    if validated.space_id is None:
        if validated.subject_id != actor.id or validated.visibility != "private":
            raise TenantScopeError("personal context must remain owner-private")
    else:
        trip = await _trip_for_space(repo, tenant_id, validated.space_id)
        await _space(repo, tenant_id, validated.space_id)
        await trip_access(repo, tenant_id, user_id, trip.id, required="edit")
        stored_memberships = (
            (
                await repo.session.execute(
                    select(ContextMembershipRecord).where(
                        ContextMembershipRecord.tenant_id == tenant_id,
                        ContextMembershipRecord.space_id == validated.space_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        memberships = await _effective_memberships(
            repo, tenant_id, trip, validated.space_id, stored_memberships
        )
        active_memberships = {
            membership.person_id: membership
            for membership in memberships
            if membership.status == "active"
        }
        actor_membership = active_memberships.get(actor.id)
        subject_membership = active_memberships.get(validated.subject_id)
        if (
            actor_membership is None
            or actor_membership.role == "viewer"
            or subject_membership is None
        ):
            raise TenantScopeError("context write requires active space membership")
    typed_value = (
        VALUE_TYPES[validated.kind].model_validate(validated.value).model_dump(mode="json")
    )
    row = ContextFactRecord(
        id=validated.id,
        tenant_id=tenant_id,
        owner_person_id=validated.owner_person_id,
        subject_id=validated.subject_id,
        kind=validated.kind,
        value_json=typed_value,
        strength=validated.strength,
        confidence=Decimal(str(validated.confidence)) if validated.confidence is not None else None,
        space_id=validated.space_id,
        visibility=validated.visibility,
        provenance_json=validated.provenance.model_dump(mode="json"),
    )
    repo.session.add(row)
    await repo.session.flush()
    await _event(
        repo,
        tenant_id,
        "context.preference_added",
        "context_fact",
        row.id,
        actor_user_id=user_id,
        payload={
            "fact_id": str(row.id),
            "space_id": str(row.space_id) if row.space_id is not None else None,
        },
        idempotency_key=f"context:fact:{row.id}",
    )
    return _fact_dto(row)


async def grant_context_fact(
    repo,
    tenant_id: UUID,
    user_id: UUID,
    grant: ContextGrant | Mapping[str, Any],
) -> ContextGrant:
    """Grant a fact only from the fact owner's authenticated account."""

    validated = ContextGrant.model_validate(grant)
    if validated.tenant_id != tenant_id:
        raise TenantScopeError("grant is not in tenant scope")
    fact = (
        await repo.session.execute(
            select(ContextFactRecord).where(
                ContextFactRecord.tenant_id == tenant_id,
                ContextFactRecord.id == validated.fact_id,
            )
        )
    ).scalar_one_or_none()
    if fact is None:
        raise TenantScopeError("context fact is not available")
    actor = await ensure_user_person(repo, tenant_id, user_id)
    if fact.owner_person_id != actor.id:
        raise TenantScopeError("only the fact owner may grant context")
    trip = await _trip_for_space(repo, tenant_id, validated.space_id)
    await _space(repo, tenant_id, validated.space_id)
    await trip_access(repo, tenant_id, user_id, trip.id, required="edit")
    stored_memberships = (
        (
            await repo.session.execute(
                select(ContextMembershipRecord).where(
                    ContextMembershipRecord.tenant_id == tenant_id,
                    ContextMembershipRecord.space_id == validated.space_id,
                )
            )
        )
        .scalars()
        .all()
    )
    memberships = await _effective_memberships(
        repo, tenant_id, trip, validated.space_id, stored_memberships
    )
    actor_membership = next(
        (
            membership
            for membership in memberships
            if membership.person_id == actor.id and membership.status == "active"
        ),
        None,
    )
    if actor_membership is None or actor_membership.role == "viewer":
        raise TenantScopeError("fact grant requires active space membership")
    row = (
        await repo.session.execute(
            select(ContextGrantRecord)
            .where(
                ContextGrantRecord.tenant_id == tenant_id,
                ContextGrantRecord.fact_id == validated.fact_id,
                ContextGrantRecord.space_id == validated.space_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        row = ContextGrantRecord(
            id=uuid4(),
            tenant_id=tenant_id,
            fact_id=validated.fact_id,
            space_id=validated.space_id,
            allow_use=validated.allow_use,
            allow_disclosure=validated.allow_disclosure,
            active=validated.active,
        )
        repo.session.add(row)
    else:
        if (row.allow_use, row.allow_disclosure, row.active) == (
            validated.allow_use,
            validated.allow_disclosure,
            validated.active,
        ):
            return _grant_dto(row)
        row.allow_use = validated.allow_use
        row.allow_disclosure = validated.allow_disclosure
        row.active = validated.active
    await repo.session.flush()
    await _event(
        repo,
        tenant_id,
        "context.grant_changed",
        "context_grant",
        row.id,
        actor_user_id=user_id,
        payload={
            "fact_id": str(row.fact_id),
            "space_id": str(row.space_id),
        },
        idempotency_key=f"context:grant:{row.id}:{row.updated_at.isoformat()}",
    )
    return _grant_dto(row)


__all__ = [
    "add_context_fact",
    "compile_trip_context",
    "grant_context_fact",
]
