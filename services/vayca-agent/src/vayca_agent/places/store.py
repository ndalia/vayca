"""Tenant-scoped canonical place materialization and PostGIS queries."""

from __future__ import annotations

import math
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from vayca_agent.db.models import (
    PlaceExternalIdentity,
    PlaceFactRecord,
    PlaceProviderBudgetRecord,
    PlaceRecord,
    User,
)
from vayca_agent.recommendation.identity import normalize_name

from .corpus import CorpusDelta, CorpusPlace

FSQ_PROVIDER = "foursquare"
_APPROVED_DURABLE_SOURCES = {
    "editorial",
    "fsq",
    "foursquare",
    "manual",
    "merchant",
    "overture",
    "recommendation_engine",
    "system",
    "user",
    "vayca",
    "vayca_user",
}


class PlaceStoreError(RuntimeError):
    """Base exception for canonical place persistence."""


class PostGISRequiredError(PlaceStoreError):
    """Raised when a hot spatial query cannot use PostGIS."""


class ProviderBudgetExceeded(PlaceStoreError):
    """Raised when a provider reservation would exceed its daily user quota."""

    def __init__(
        self,
        provider: str,
        usage_date: date,
        *,
        requested_calls: int,
        requested_cost: Decimal,
        max_calls: int,
        max_cost: Decimal,
    ) -> None:
        self.provider = provider
        self.usage_date = usage_date
        self.requested_calls = requested_calls
        self.requested_cost = requested_cost
        self.max_calls = max_calls
        self.max_cost = max_cost
        super().__init__(f"daily provider budget exhausted for {provider}")


class AmbiguousPlaceMatch(PlaceStoreError):
    """Reserved for callers that require an explicit identity review."""

    def __init__(self, message: str, candidates: Sequence[UUID] = ()) -> None:
        super().__init__(message)
        self.candidates = tuple(candidates)


@dataclass(frozen=True, slots=True)
class PlaceMatch:
    """Explainable result of conservative canonical identity matching."""

    place_id: UUID | None
    confidence: Decimal
    method: str
    ambiguous: bool = False
    candidate_ids: tuple[UUID, ...] = ()


class PlaceStore:
    """Persist canonical places and durable facts inside one tenant scope.

    ``unit_of_work_factory`` should create the same ``UnitOfWork`` used by the
    API and workers.  Provider IDs are unique only within a tenant by design.
    """

    def __init__(self, unit_of_work_factory: Any) -> None:
        """Accept either a UOW factory or an existing Repository session.

        Passing a repository keeps API-authenticated mutations in their
        caller's transaction.  A factory remains useful for workers and CLI
        jobs that own a complete transaction per operation.
        """

        self._unit_of_work_factory = unit_of_work_factory

    @asynccontextmanager
    async def _scope(self) -> AsyncIterator[Any]:
        if callable(self._unit_of_work_factory):
            async with self._unit_of_work_factory() as uow:
                yield uow
            return
        session = getattr(self._unit_of_work_factory, "session", None)
        if session is None:
            raise TypeError("PlaceStore expects a UOW factory or Repository")
        yield SimpleNamespace(session=session)

    async def get_place(self, tenant_id: UUID, place_id: UUID) -> PlaceRecord | None:
        async with self._scope() as uow:
            return await uow.session.scalar(
                select(PlaceRecord).where(
                    PlaceRecord.tenant_id == tenant_id,
                    PlaceRecord.id == place_id,
                )
            )

    async def get_external_identity(
        self,
        tenant_id: UUID,
        provider: str,
        provider_place_id: str,
    ) -> PlaceExternalIdentity | None:
        async with self._scope() as uow:
            return await uow.session.scalar(
                select(PlaceExternalIdentity).where(
                    PlaceExternalIdentity.tenant_id == tenant_id,
                    PlaceExternalIdentity.provider == provider,
                    PlaceExternalIdentity.provider_place_id == provider_place_id,
                )
            )

    async def get_by_external_id(
        self,
        tenant_id: UUID,
        provider: str,
        external_id: str,
        *,
        follow_redirect: bool = True,
    ) -> PlaceRecord | None:
        """Resolve a provider ID, following retained merge redirects."""

        current_provider = provider.strip()
        current_id = external_id.strip()
        visited: set[tuple[str, str]] = set()
        async with self._scope() as uow:
            while current_id:
                key = (current_provider, current_id)
                if key in visited:
                    raise PlaceStoreError("place redirect history contains a cycle")
                visited.add(key)
                identity = await uow.session.scalar(
                    select(PlaceExternalIdentity).where(
                        PlaceExternalIdentity.tenant_id == tenant_id,
                        PlaceExternalIdentity.provider == current_provider,
                        PlaceExternalIdentity.provider_place_id == current_id,
                    )
                )
                if identity is None:
                    return None
                metadata = identity.metadata_json or {}
                status = str(metadata.get("status") or "active").casefold()
                redirect = str(metadata.get("redirect_to") or "").strip()
                if status in {"removed", "deleted"}:
                    return None
                if follow_redirect and redirect:
                    current_id = redirect
                    current_provider = str(metadata.get("redirect_provider") or current_provider)
                    continue
                return await uow.session.scalar(
                    select(PlaceRecord).where(
                        PlaceRecord.tenant_id == tenant_id,
                        PlaceRecord.id == identity.place_id,
                    )
                )
            return None

    async def reserve_provider_budget(
        self,
        tenant_id: UUID,
        user_id: UUID,
        *,
        provider: str,
        usage_date: date,
        calls: int,
        cost_usd: Decimal | float,
        max_calls: int,
        max_cost_usd: Decimal | float,
    ) -> PlaceProviderBudgetRecord | None:
        """Atomically reserve a user's provider calls and cost for one date."""

        provider = provider.strip().casefold()
        if not provider:
            raise ValueError("provider is required")
        if calls < 0 or max_calls < 0:
            raise ValueError("provider call budgets must be non-negative")
        cost = Decimal(str(cost_usd))
        max_cost = Decimal(str(max_cost_usd))
        if not cost.is_finite() or not max_cost.is_finite() or cost < 0 or max_cost < 0:
            raise ValueError("provider cost budgets must be non-negative")
        if calls == 0 and cost != 0:
            raise ValueError("provider cost cannot be reserved without provider calls")
        if calls == 0 and cost == 0:
            return None
        if calls > max_calls or cost > max_cost:
            raise ProviderBudgetExceeded(
                provider,
                usage_date,
                requested_calls=calls,
                requested_cost=cost,
                max_calls=max_calls,
                max_cost=max_cost,
            )
        async with self._scope() as uow:
            user = await uow.session.scalar(
                select(User.id).where(User.tenant_id == tenant_id, User.id == user_id)
            )
            if user is None:
                raise PlaceStoreError("user is outside tenant scope")
            table = PlaceProviderBudgetRecord
            dialect = uow.session.get_bind().dialect.name
            insert: Any = postgres_insert if dialect == "postgresql" else sqlite_insert
            statement = insert(table).values(
                tenant_id=tenant_id,
                user_id=user_id,
                usage_date=usage_date,
                provider=provider,
                reserved_calls=calls,
                reserved_cost_usd=cost,
            )
            statement = statement.on_conflict_do_update(
                index_elements=["tenant_id", "user_id", "usage_date", "provider"],
                set_={
                    "reserved_calls": table.reserved_calls + calls,
                    "reserved_cost_usd": table.reserved_cost_usd + cost,
                },
                where=(
                    (table.reserved_calls + calls <= max_calls)
                    & (table.reserved_cost_usd + cost <= max_cost)
                ),
            ).returning(table)
            row = (await uow.session.execute(statement)).scalar_one_or_none()
            if row is None:
                raise ProviderBudgetExceeded(
                    provider,
                    usage_date,
                    requested_calls=calls,
                    requested_cost=cost,
                    max_calls=max_calls,
                    max_cost=max_cost,
                )
            return row

    async def apply_corpus_delta(
        self,
        tenant_id: UUID,
        delta: CorpusDelta,
        *,
        provider: str | None = None,
        source: str = "fsq_places_os_delta",
    ) -> UUID | None:
        """Apply a corpus delta while retaining removal and merge history."""

        effective_provider = (provider or delta.provider or FSQ_PROVIDER).strip()
        identifier = delta.external_id.strip()
        if not identifier:
            raise ValueError("corpus delta external_id is required")
        action = delta.action.casefold().strip()
        _validate_persistence_policy(
            source,
            {"provider": effective_provider, "retain_raw_value": False},
            durable=True,
            ephemeral=False,
        )
        if action in {"add", "update"}:
            if delta.place is None:
                existing = await self.get_by_external_id(tenant_id, effective_provider, identifier)
                return existing.id if existing is not None else None
            place_id = await self.materialize_corpus_place(
                tenant_id,
                delta.place,
                provider=effective_provider,
                release_id=delta.release_id,
                source=source,
            )
            await self.record_fact(
                tenant_id,
                place_id,
                fact_type="corpus_delta",
                value={
                    "action": action,
                    "provider": effective_provider,
                    "external_id": identifier,
                    "redirect_to": delta.redirect_to,
                },
                source=source,
                source_external_id=identifier,
                observed_at=delta.observed_at,
                confidence=1.0,
                provenance={"release_id": delta.release_id, "action": action},
                provider_policy={"retain_identifier": True, "retain_raw_value": False},
            )
            return place_id

        async with self._scope() as uow:
            identity = await uow.session.scalar(
                select(PlaceExternalIdentity).where(
                    PlaceExternalIdentity.tenant_id == tenant_id,
                    PlaceExternalIdentity.provider == effective_provider,
                    PlaceExternalIdentity.provider_place_id == identifier,
                )
            )
            if identity is None:
                return None
            canonical = await uow.session.scalar(
                select(PlaceRecord).where(
                    PlaceRecord.tenant_id == tenant_id,
                    PlaceRecord.id == identity.place_id,
                )
            )
            if canonical is None:
                raise PlaceStoreError("place identity points to a missing canonical place")
            metadata = dict(identity.metadata_json or {})
            target_id: UUID | None = None
            if action in {"merge", "redirect"}:
                target = (delta.redirect_to or "").strip()
                if not target:
                    raise ValueError("merge/redirect delta requires redirect_to")
                target_identity = await uow.session.scalar(
                    select(PlaceExternalIdentity).where(
                        PlaceExternalIdentity.tenant_id == tenant_id,
                        PlaceExternalIdentity.provider == effective_provider,
                        PlaceExternalIdentity.provider_place_id == target,
                    )
                )
                if target_identity is not None:
                    target_id = target_identity.place_id
                metadata.update(
                    {
                        "status": "redirected",
                        "redirect_to": target,
                        "redirect_provider": effective_provider,
                    }
                )
                canonical.operating_status = "MERGED"
            elif action in {"remove", "delete"}:
                metadata["status"] = "removed"
                canonical.operating_status = "CLOSED"
            else:
                raise ValueError(f"unsupported corpus delta action: {delta.action}")
            identity.metadata_json = metadata
            uow.session.add(
                PlaceFactRecord(
                    tenant_id=tenant_id,
                    place_id=canonical.id,
                    fact_type="corpus_delta",
                    value_json={
                        "action": action,
                        "provider": effective_provider,
                        "external_id": identifier,
                        "redirect_to": delta.redirect_to,
                    },
                    source=source,
                    source_external_id=identifier,
                    observed_at=delta.observed_at,
                    confidence=Decimal("1.0"),
                    provenance_json={"release_id": delta.release_id, "action": action},
                    provider_policy_json={"retain_identifier": True, "retain_raw_value": False},
                )
            )
            await uow.session.flush()
            return target_id or canonical.id

    async def resolve_corpus_place(
        self,
        tenant_id: UUID,
        place: CorpusPlace,
        *,
        provider: str | None = None,
    ) -> PlaceMatch:
        """Resolve an incoming row without writing it.

        A provider identity is authoritative within a tenant.  Name-only and
        weakly supported matches are deliberately left unresolved so a caller
        can materialize a separate canonical row and retain ambiguity evidence.
        """

        identifier = _external_id(place)
        effective_provider = (provider or place.provider or FSQ_PROVIDER).strip()
        if not identifier:
            raise ValueError("corpus place ID is required")
        async with self._scope() as uow:
            identity = await uow.session.scalar(
                select(PlaceExternalIdentity).where(
                    PlaceExternalIdentity.tenant_id == tenant_id,
                    PlaceExternalIdentity.provider == effective_provider,
                    PlaceExternalIdentity.provider_place_id == identifier,
                )
            )
            if identity is not None:
                return PlaceMatch(
                    place_id=identity.place_id,
                    confidence=Decimal("1.0"),
                    method="provider_id",
                )
            candidates = await _candidate_rows(uow.session, tenant_id, place)
            return _choose_match(place, candidates)

    async def materialize_corpus_place(
        self,
        tenant_id: UUID,
        place: CorpusPlace,
        *,
        provider: str | None = None,
        release_id: str | None = None,
        source: str = "fsq_places_os",
    ) -> UUID:
        """Materialize one cold corpus row into a stable tenant-scoped UUID."""

        identifier = _external_id(place)
        effective_provider = (provider or place.provider or FSQ_PROVIDER).strip()
        if not identifier:
            raise ValueError("corpus place ID is required")
        if not place.name.strip():
            raise ValueError("corpus place name is required")
        _validate_persistence_policy(
            source,
            {"provider": effective_provider, "retain_raw_value": False},
            durable=True,
            ephemeral=False,
        )
        now = datetime.now(UTC)
        effective_release = release_id or place.release_id
        async with self._scope() as uow:
            identity = await uow.session.scalar(
                select(PlaceExternalIdentity).where(
                    PlaceExternalIdentity.tenant_id == tenant_id,
                    PlaceExternalIdentity.provider == effective_provider,
                    PlaceExternalIdentity.provider_place_id == identifier,
                )
            )
            match: PlaceMatch
            if identity is not None:
                canonical = await uow.session.scalar(
                    select(PlaceRecord).where(
                        PlaceRecord.tenant_id == tenant_id,
                        PlaceRecord.id == identity.place_id,
                    )
                )
                if canonical is None:
                    raise PlaceStoreError("place identity points to a missing canonical place")
                identity.last_seen_at = now
                match = PlaceMatch(
                    place_id=canonical.id,
                    confidence=Decimal("1.0"),
                    method="provider_id",
                )
                _refresh_canonical(canonical, place)
                metadata = dict(identity.metadata_json or {})
                if place.license_metadata:
                    metadata["license"] = dict(place.license_metadata)
                    identity.metadata_json = metadata
                if place.active:
                    if str(metadata.get("status") or "").casefold() in {"removed", "deleted"}:
                        metadata.pop("status", None)
                        identity.metadata_json = metadata
            else:
                candidates = await _candidate_rows(uow.session, tenant_id, place)
                match = _choose_match(place, candidates)
                if match.place_id is not None and not match.ambiguous:
                    canonical = next(item for item in candidates if item.id == match.place_id)
                    _refresh_canonical(canonical, place)
                else:
                    canonical = _new_canonical(tenant_id, place, now)
                    uow.session.add(canonical)
                    await uow.session.flush()
                    match = PlaceMatch(
                        place_id=canonical.id,
                        confidence=Decimal("0.5" if match.ambiguous else "0.8"),
                        method="new_canonical_after_ambiguous"
                        if match.ambiguous
                        else "new_canonical",
                        ambiguous=match.ambiguous,
                        candidate_ids=match.candidate_ids,
                    )
                identity = PlaceExternalIdentity(
                    tenant_id=tenant_id,
                    place_id=canonical.id,
                    provider=effective_provider,
                    provider_place_id=identifier,
                    match_confidence=match.confidence,
                    metadata_json={
                        "source": source,
                        "release_id": effective_release,
                        "license": dict(place.license_metadata),
                        "matching_method": match.method,
                        "ambiguous": match.ambiguous,
                        "candidate_ids": [str(item) for item in match.candidate_ids],
                    },
                )
                uow.session.add(identity)
                await uow.session.flush()

            uow.session.add(
                PlaceFactRecord(
                    tenant_id=tenant_id,
                    place_id=canonical.id,
                    fact_type="corpus_identity_observation",
                    value_json={
                        "provider": effective_provider,
                        "provider_place_id": identifier,
                        "release_id": effective_release,
                        "active": place.active,
                    },
                    source=source,
                    source_external_id=identifier,
                    observed_at=now,
                    confidence=match.confidence,
                    provenance_json={
                        "source": source,
                        "release_id": effective_release,
                        "license": dict(place.license_metadata),
                        "matching_method": match.method,
                    },
                    provider_policy_json={"retain_identifier": True, "retain_raw_value": False},
                )
            )
            await uow.session.flush()
            return canonical.id

    async def materialize_place(
        self,
        tenant_id: UUID,
        place: CorpusPlace,
        **kwargs: Any,
    ) -> UUID:
        """Compatibility name for workers materializing corpus rows."""

        return await self.materialize_corpus_place(tenant_id, place, **kwargs)

    async def create_user_place(
        self,
        tenant_id: UUID,
        user_id: UUID,
        *,
        name: str,
        latitude: float | Decimal | None = None,
        longitude: float | Decimal | None = None,
        address: str | None = None,
        city: str | None = None,
        region: str | None = None,
        country: str | None = None,
        category: str = "user_place",
        source: str = "vayca_user",
    ) -> UUID:
        """Create a user-supplied canonical place with provenance."""

        if not name.strip():
            raise ValueError("place name is required")
        if (latitude is None) != (longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        if latitude is not None and longitude is not None:
            _validate_coordinate(float(latitude), float(longitude))
        _validate_persistence_policy(
            source,
            {"provider": source, "retain_raw_value": True},
            durable=True,
            ephemeral=False,
        )
        now = datetime.now(UTC)
        async with self._scope() as uow:
            user = await uow.session.scalar(
                select(User.id).where(User.id == user_id, User.tenant_id == tenant_id)
            )
            if user is None:
                raise PlaceStoreError("user is outside tenant scope")
            canonical = PlaceRecord(
                tenant_id=tenant_id,
                canonical_name=name.strip()[:300],
                normalized_name=normalize_name(name)[:300],
                latitude=_decimal_coordinate(latitude),
                longitude=_decimal_coordinate(longitude),
                address=_trim(address, 500),
                city=_trim(city, 200),
                region=_trim(region, 200),
                country=_trim(country, 100),
                primary_category=category.strip()[:100] or "user_place",
                category_hierarchy=[category.strip()[:100] or "user_place"],
                alternate_categories=[],
                website=None,
                phone=None,
                operating_status="UNKNOWN",
                last_verified_at=now,
            )
            uow.session.add(canonical)
            await uow.session.flush()
            uow.session.add(
                PlaceFactRecord(
                    tenant_id=tenant_id,
                    place_id=canonical.id,
                    actor_user_id=user_id,
                    fact_type="place_origin",
                    value_json={"kind": "user_created", "user_id": str(user_id)},
                    source=source,
                    source_external_id=str(user_id),
                    observed_at=now,
                    confidence=Decimal("1.0"),
                    provenance_json={"actor_user_id": str(user_id), "source": source},
                    provider_policy_json={"retain_identifier": False, "retain_raw_value": True},
                )
            )
            await uow.session.flush()
            return canonical.id

    async def create_place(self, tenant_id: UUID, user_id: UUID, **kwargs: Any) -> UUID:
        """Compatibility name for the API's user-created place flow."""

        return await self.create_user_place(tenant_id, user_id, **kwargs)

    async def attach_external_identity(
        self,
        tenant_id: UUID,
        place_id: UUID,
        *,
        provider: str,
        provider_place_id: str,
        match_confidence: float | Decimal = 1.0,
        metadata: Mapping[str, Any] | None = None,
    ) -> PlaceExternalIdentity:
        """Attach one tenant-scoped provider ID without reassigning conflicts."""

        if not provider.strip() or not provider_place_id.strip():
            raise ValueError("provider and provider_place_id are required")
        confidence = Decimal(str(match_confidence))
        if not 0 <= confidence <= 1:
            raise ValueError("match_confidence must be between 0 and 1")
        async with self._scope() as uow:
            place = await uow.session.scalar(
                select(PlaceRecord).where(
                    PlaceRecord.tenant_id == tenant_id,
                    PlaceRecord.id == place_id,
                )
            )
            if place is None:
                raise PlaceStoreError("canonical place is outside tenant scope")
            existing = await uow.session.scalar(
                select(PlaceExternalIdentity).where(
                    PlaceExternalIdentity.tenant_id == tenant_id,
                    PlaceExternalIdentity.provider == provider,
                    PlaceExternalIdentity.provider_place_id == provider_place_id,
                )
            )
            if existing is not None:
                if existing.place_id != place_id:
                    raise PlaceStoreError("provider identity is already attached to another place")
                existing.last_seen_at = datetime.now(UTC)
                return existing
            identity = PlaceExternalIdentity(
                tenant_id=tenant_id,
                place_id=place_id,
                provider=provider,
                provider_place_id=provider_place_id,
                match_confidence=confidence,
                metadata_json=dict(metadata or {}),
            )
            uow.session.add(identity)
            await uow.session.flush()
            return identity

    async def record_fact(
        self,
        tenant_id: UUID,
        place_id: UUID,
        *,
        fact_type: str,
        value: Any,
        source: str = "vayca",
        source_external_id: str | None = None,
        observed_at: datetime | None = None,
        valid_from: datetime | None = None,
        valid_until: datetime | None = None,
        confidence: float | Decimal = 0.5,
        freshness_expires_at: datetime | None = None,
        provenance: Mapping[str, Any] | None = None,
        evidence: Mapping[str, Any] | None = None,
        provider_policy: Mapping[str, Any] | None = None,
        durable: bool = True,
        ephemeral: bool = False,
    ) -> UUID:
        """Append a structured fact; existing observations remain immutable."""

        _validate_fact_fields(fact_type, source, confidence)
        _validate_persistence_policy(source, provider_policy, durable=durable, ephemeral=ephemeral)
        now = _utc(observed_at or datetime.now(UTC), "observed_at")
        async with self._scope() as uow:
            place = await uow.session.scalar(
                select(PlaceRecord).where(
                    PlaceRecord.tenant_id == tenant_id,
                    PlaceRecord.id == place_id,
                )
            )
            if place is None:
                raise PlaceStoreError("canonical place is outside tenant scope")
            fact = PlaceFactRecord(
                tenant_id=tenant_id,
                place_id=place_id,
                fact_type=fact_type.strip(),
                value_json=_json_safe(value),
                source=source.strip(),
                source_external_id=source_external_id,
                observed_at=now,
                valid_from=_utc(valid_from, "valid_from"),
                valid_until=_utc(valid_until, "valid_until"),
                confidence=Decimal(str(confidence)),
                freshness_expires_at=_utc(freshness_expires_at, "freshness_expires_at"),
                provenance_json=_json_safe(dict(provenance or {})),
                evidence_json=_json_safe(dict(evidence or {})),
                provider_policy_json=_json_safe(dict(provider_policy or {})),
                durable=durable,
                ephemeral=ephemeral,
            )
            uow.session.add(fact)
            await uow.session.flush()
            return fact.id

    async def add_fact(self, tenant_id: UUID, place_id: UUID, **kwargs: Any) -> UUID:
        """API-facing alias for :meth:`record_fact`."""

        return await self.record_fact(tenant_id, place_id, **kwargs)

    async def list_facts(
        self,
        tenant_id: UUID,
        place_id: UUID,
        *,
        fact_type: str | None = None,
        include_expired: bool = True,
        as_of: datetime | None = None,
    ) -> list[PlaceFactRecord]:
        """List observations in observation order, preserving provenance."""

        async with self._scope() as uow:
            statement = select(PlaceFactRecord).where(
                PlaceFactRecord.tenant_id == tenant_id,
                PlaceFactRecord.place_id == place_id,
            )
            if fact_type:
                statement = statement.where(PlaceFactRecord.fact_type == fact_type)
            if not include_expired:
                effective = _utc(as_of or datetime.now(UTC), "as_of")
                statement = statement.where(
                    (PlaceFactRecord.freshness_expires_at.is_(None))
                    | (PlaceFactRecord.freshness_expires_at > effective)
                )
            statement = statement.order_by(
                PlaceFactRecord.observed_at.asc(), PlaceFactRecord.created_at.asc()
            )
            return list((await uow.session.execute(statement)).scalars().all())

    async def latest_fact(
        self,
        tenant_id: UUID,
        place_id: UUID,
        fact_type: str,
    ) -> PlaceFactRecord | None:
        async with self._scope() as uow:
            return await uow.session.scalar(
                select(PlaceFactRecord)
                .where(
                    PlaceFactRecord.tenant_id == tenant_id,
                    PlaceFactRecord.place_id == place_id,
                    PlaceFactRecord.fact_type == fact_type,
                )
                .order_by(PlaceFactRecord.observed_at.desc(), PlaceFactRecord.created_at.desc())
                .limit(1)
            )

    async def query_bbox(
        self,
        tenant_id: UUID,
        min_latitude: float,
        min_longitude: float,
        max_latitude: float,
        max_longitude: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[PlaceRecord]:
        """Query canonical places through PostGIS geometry predicates."""

        _validate_bbox(min_latitude, min_longitude, max_latitude, max_longitude)
        point = _place_point_sql()
        envelope = (
            "ST_MakeEnvelope(:min_longitude, :min_latitude, :max_longitude, :max_latitude, 4326)"
        )
        condition = f"ST_Intersects({point}, {envelope})"
        return await self._spatial_query(
            tenant_id,
            condition,
            {
                "min_latitude": min_latitude,
                "min_longitude": min_longitude,
                "max_latitude": max_latitude,
                "max_longitude": max_longitude,
            },
            category=category,
            limit=limit,
        )

    async def query_radius(
        self,
        tenant_id: UUID,
        latitude: float,
        longitude: float,
        radius_meters: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[PlaceRecord]:
        """Query canonical places within a PostGIS geography radius."""

        _validate_coordinate(latitude, longitude)
        if radius_meters <= 0:
            raise ValueError("radius_meters must be positive")
        point = _place_point_sql()
        target = "ST_SetSRID(ST_MakePoint(:longitude, :latitude), 4326)::geography"
        condition = f"ST_DWithin({point}::geography, {target}, :radius_meters)"
        distance = f"ST_Distance({point}::geography, {target})"
        return await self._spatial_query(
            tenant_id,
            condition,
            {
                "latitude": latitude,
                "longitude": longitude,
                "radius_meters": radius_meters,
            },
            category=category,
            limit=limit,
            order_by=distance,
        )

    async def query_corridor(
        self,
        tenant_id: UUID,
        origin_latitude: float,
        origin_longitude: float,
        destination_latitude: float,
        destination_longitude: float,
        max_detour_meters: float,
        *,
        category: str | None = None,
        limit: int = 100,
    ) -> list[PlaceRecord]:
        """Query places within a PostGIS geography corridor around a route."""

        _validate_coordinate(origin_latitude, origin_longitude)
        _validate_coordinate(destination_latitude, destination_longitude)
        if max_detour_meters <= 0:
            raise ValueError("max_detour_meters must be positive")
        line = (
            f"LINESTRING({origin_longitude:.7f} {origin_latitude:.7f}, "
            f"{destination_longitude:.7f} {destination_latitude:.7f})"
        )
        point = _place_point_sql()
        corridor = "ST_GeogFromText(:corridor_wkt)"
        condition = f"ST_DWithin({point}::geography, {corridor}, :max_detour_meters)"
        distance = f"ST_Distance({point}::geography, {corridor})"
        return await self._spatial_query(
            tenant_id,
            condition,
            {"corridor_wkt": line, "max_detour_meters": max_detour_meters},
            category=category,
            limit=limit,
            order_by=distance,
        )

    async def _spatial_query(
        self,
        tenant_id: UUID,
        condition: str,
        parameters: Mapping[str, Any],
        *,
        category: str | None,
        limit: int,
        order_by: str | None = None,
    ) -> list[PlaceRecord]:
        _validate_limit(limit)
        async with self._scope() as uow:
            await _require_postgis(uow.session)
            statement = select(PlaceRecord).where(
                PlaceRecord.tenant_id == tenant_id,
                PlaceRecord.latitude.is_not(None),
                PlaceRecord.longitude.is_not(None),
                PlaceRecord.operating_status.not_in(("CLOSED", "MERGED")),
                text(condition),
            )
            if category:
                statement = statement.where(PlaceRecord.primary_category == category)
            if order_by:
                statement = statement.order_by(text(order_by))
            else:
                statement = statement.order_by(PlaceRecord.id.asc())
            statement = statement.limit(limit)
            return list((await uow.session.execute(statement, dict(parameters))).scalars().all())


async def _require_postgis(session: Any) -> None:
    try:
        await session.execute(text("SELECT postgis_version()"))
    except Exception as exc:
        raise PostGISRequiredError(
            "PostGIS is required for canonical place spatial queries; enable the extension"
        ) from exc


async def _candidate_rows(session: Any, tenant_id: UUID, place: CorpusPlace) -> list[PlaceRecord]:
    normalized = normalize_name(place.name)
    if not normalized:
        return []
    result = await session.execute(
        select(PlaceRecord)
        .where(
            PlaceRecord.tenant_id == tenant_id,
            PlaceRecord.normalized_name == normalized[:300],
        )
        .order_by(PlaceRecord.id.asc())
        .limit(50)
    )
    candidates = list(result.scalars().all())
    if not candidates:
        return []
    private_ids = set(
        (
            await session.scalars(
                select(PlaceFactRecord.place_id).where(
                    PlaceFactRecord.tenant_id == tenant_id,
                    PlaceFactRecord.place_id.in_([item.id for item in candidates]),
                    PlaceFactRecord.fact_type == "place_origin",
                    PlaceFactRecord.source == "vayca_user",
                )
            )
        ).all()
    )
    return [item for item in candidates if item.id not in private_ids]


def _choose_match(place: CorpusPlace, candidates: Sequence[PlaceRecord]) -> PlaceMatch:
    scored = sorted(
        ((_match_score(place, candidate), candidate) for candidate in candidates),
        key=lambda item: (-item[0][0], str(item[1].id)),
    )
    if not scored:
        return PlaceMatch(None, Decimal("0"), "no_candidate")
    (best_score, _signals), best = scored[0]
    second_score = scored[1][0][0] if len(scored) > 1 else 0.0
    ambiguous = best_score >= 0.44 and best_score - second_score < 0.15
    if best_score >= 0.8 and not ambiguous:
        return PlaceMatch(
            place_id=best.id,
            confidence=Decimal(str(min(1.0, best_score))),
            method="conservative_fields",
            candidate_ids=tuple(item.id for _, item in scored[:5]),
        )
    return PlaceMatch(
        place_id=None,
        confidence=Decimal(str(min(1.0, best_score))),
        method="ambiguous_candidates" if ambiguous else "insufficient_fields",
        ambiguous=ambiguous,
        candidate_ids=tuple(item.id for _, item in scored[:5]),
    )


def _match_score(place: CorpusPlace, candidate: PlaceRecord) -> tuple[float, tuple[str, ...]]:
    score = 0.0
    signals: list[str] = []
    if normalize_name(place.name) == candidate.normalized_name:
        score += 0.35
        signals.append("name")
    if (
        place.address
        and candidate.address
        and _normalize_text(place.address) == _normalize_text(candidate.address)
    ):
        score += 0.2
        signals.append("address")
    if (
        place.locality
        and candidate.city
        and _normalize_text(place.locality) == _normalize_text(candidate.city)
    ):
        score += 0.1
        signals.append("locality")
    if place.categories and candidate.primary_category:
        if any(
            _normalize_text(item) == _normalize_text(candidate.primary_category)
            for item in place.categories
        ):
            score += 0.1
            signals.append("category")
    distance = _distance_m(place.latitude, place.longitude, candidate.latitude, candidate.longitude)
    if distance <= 50:
        score += 0.4
        signals.append("coordinates_50m")
    elif distance <= 250:
        score += 0.25
        signals.append("coordinates_250m")
    elif distance <= 1_000:
        score += 0.1
        signals.append("coordinates_1km")
    if place.website and candidate.website and _domain(place.website) == _domain(candidate.website):
        score += 0.15
        signals.append("website")
    if place.phone and candidate.phone and _digits(place.phone) == _digits(candidate.phone):
        score += 0.2
        signals.append("phone")
    return min(1.0, score), tuple(signals)


def _new_canonical(tenant_id: UUID, place: CorpusPlace, now: datetime) -> PlaceRecord:
    categories = list(place.categories[:20])
    primary = (categories[0] if categories else "place")[:100]
    return PlaceRecord(
        tenant_id=tenant_id,
        canonical_name=place.name.strip()[:300],
        normalized_name=normalize_name(place.name)[:300],
        latitude=_decimal_coordinate(place.latitude),
        longitude=_decimal_coordinate(place.longitude),
        address=_trim(place.address, 500),
        city=_trim(place.locality, 200),
        region=_trim(place.region, 200),
        country=_trim(place.country, 100),
        primary_category=primary,
        category_hierarchy=categories,
        alternate_categories=categories[1:10],
        website=_trim(place.website, 2_000),
        phone=_trim(place.phone, 100),
        operating_status="CLOSED" if not place.active else "UNKNOWN",
        last_verified_at=now,
    )


def _refresh_canonical(canonical: PlaceRecord, place: CorpusPlace) -> None:
    """Refresh provider-normalized fields while retaining private identity."""

    if place.name.strip():
        canonical.canonical_name = place.name.strip()[:300]
        canonical.normalized_name = normalize_name(place.name)[:300]
    for field, value, length in (
        ("address", place.address, 500),
        ("city", place.locality, 200),
        ("region", place.region, 200),
        ("country", place.country, 100),
        ("website", place.website, 2_000),
        ("phone", place.phone, 100),
    ):
        if value:
            setattr(canonical, field, _trim(value, length))
    if place.latitude is not None and place.longitude is not None:
        canonical.latitude = _decimal_coordinate(place.latitude)
        canonical.longitude = _decimal_coordinate(place.longitude)
    categories = list(place.categories[:20])
    if categories:
        canonical.primary_category = categories[0][:100]
        canonical.category_hierarchy = categories
        canonical.alternate_categories = categories[1:10]
    if not place.active:
        canonical.operating_status = "CLOSED"
    elif canonical.operating_status in {"CLOSED", "REMOVED"}:
        canonical.operating_status = "UNKNOWN"
    canonical.last_verified_at = datetime.now(UTC)


def _place_point_sql() -> str:
    return (
        "ST_SetSRID(ST_MakePoint(places.longitude::double precision, "
        "places.latitude::double precision), 4326)"
    )


def _validate_bbox(min_lat: float, min_lon: float, max_lat: float, max_lon: float) -> None:
    if min_lat > max_lat or min_lon > max_lon:
        raise ValueError("bbox minimums must not exceed maximums")
    _validate_coordinate(min_lat, min_lon)
    _validate_coordinate(max_lat, max_lon)


def _validate_coordinate(latitude: float, longitude: float) -> None:
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("coordinates are outside valid latitude/longitude ranges")


def _validate_limit(limit: int) -> None:
    if not 1 <= limit <= 5_000:
        raise ValueError("limit must be between 1 and 5000")


def _validate_fact_fields(fact_type: str, source: str, confidence: float | Decimal) -> None:
    if not fact_type.strip() or len(fact_type.strip()) > 120:
        raise ValueError("fact_type must be between 1 and 120 characters")
    if not source.strip() or len(source.strip()) > 160:
        raise ValueError("source must be between 1 and 160 characters")
    value = Decimal(str(confidence))
    if not 0 <= value <= 1:
        raise ValueError("confidence must be between 0 and 1")


def _external_id(place: CorpusPlace) -> str:
    return str(place.external_id or place.fsq_place_id).strip()


def _validate_persistence_policy(
    source: str,
    provider_policy: Mapping[str, Any] | None,
    *,
    durable: bool,
    ephemeral: bool,
) -> None:
    if ephemeral:
        raise ValueError("ephemeral provider content is request-scoped and cannot be stored")
    if not durable:
        raise ValueError("place facts must be durable to be written")
    policy = provider_policy or {}
    providers = (str(source).casefold(), str(policy.get("provider") or "").casefold())
    if any(
        marker in provider
        for provider in providers
        for marker in ("google", "places_api", "grounding")
    ):
        raise ValueError(
            "restricted provider facts cannot be stored; persist only an allowed identifier"
        )
    normalized_source = str(source).casefold().strip()
    source_approved = normalized_source in _APPROVED_DURABLE_SOURCES or any(
        normalized_source.startswith(prefix)
        for prefix in ("fsq_", "foursquare_", "vayca_", "merchant_")
    )
    if not source_approved and policy.get("approved_durable") is not True:
        raise ValueError(
            "fact source is not approved for durable storage; provide an approved policy"
        )


def _utc(value: datetime | None, field: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return value.astimezone(UTC)


def _decimal_coordinate(value: float | Decimal | None) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


def _trim(value: str | None, length: int) -> str | None:
    return value.strip()[:length] if value and value.strip() else None


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.casefold().strip())


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _domain(value: str) -> str:
    return re.sub(r"^www\.", "", value.casefold().strip().split("/", 1)[0].split(":", 1)[0])


def _distance_m(
    latitude: float | None,
    longitude: float | None,
    candidate_latitude: Decimal | None,
    candidate_longitude: Decimal | None,
) -> float:
    if (
        latitude is None
        or longitude is None
        or candidate_latitude is None
        or candidate_longitude is None
    ):
        return math.inf
    phi1, phi2 = math.radians(float(latitude)), math.radians(float(candidate_latitude))
    delta_phi = math.radians(float(candidate_latitude) - float(latitude))
    delta_lambda = math.radians(float(candidate_longitude) - float(longitude))
    value = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 6_371_008.8 * 2 * math.atan2(math.sqrt(value), math.sqrt(max(0.0, 1 - value)))


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (datetime,)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    return value


__all__ = [
    "AmbiguousPlaceMatch",
    "FSQ_PROVIDER",
    "PlaceMatch",
    "PlaceStore",
    "PlaceStoreError",
    "PostGISRequiredError",
]
