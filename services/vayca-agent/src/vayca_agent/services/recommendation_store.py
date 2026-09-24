"""Durable, tenant-scoped recommendation provenance."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select

from vayca_agent.db.models import (
    AgentRun,
    PlaceEvidenceRecord,
    PlaceExternalIdentity,
    PlaceRecord,
    PlaceScoreRecord,
    RecommendationCandidateRecord,
    RecommendationEventRecord,
    RecommendationFeatureRecord,
    RecommendationRequestRecord,
)
from vayca_agent.places.corpus import CorpusPlace
from vayca_agent.places.store import _candidate_rows, _choose_match
from vayca_agent.recommendation.freshness import evidence_expires_at
from vayca_agent.recommendation.identity import normalize_name
from vayca_agent.recommendation.models import RecommendationRequest, RecommendationResult


def _include_external_identities(canonical_places, identities):
    canonical_places.update(
        {
            (identity.provider, identity.provider_place_id): identity.place_id
            for identity in identities
        }
    )
    return canonical_places


class RecommendationStore:
    """Persist ranking provenance without storing hidden model reasoning or raw media."""

    def __init__(self, unit_of_work_factory) -> None:
        self._unit_of_work_factory = unit_of_work_factory

    async def start_request(
        self,
        tenant_id: UUID,
        user_id: UUID,
        request: RecommendationRequest,
        *,
        agent_run_id: UUID | str | None = None,
        taste_evidence_keys: Sequence[str] = (),
    ) -> None:
        if request.context.trip_id is None:
            raise ValueError("durable recommendations require a trip context")
        if request.user_id is not None and request.user_id != user_id:
            raise ValueError("recommendation request user does not match its authenticated owner")
        async with self._unit_of_work_factory() as uow:
            existing = await uow.session.scalar(
                select(RecommendationRequestRecord).where(
                    RecommendationRequestRecord.tenant_id == tenant_id,
                    RecommendationRequestRecord.id == request.request_id,
                    RecommendationRequestRecord.user_id == user_id,
                )
            )
            if existing is not None:
                return
            valid_run_id = await self._valid_run_id(uow.session, tenant_id, user_id, agent_run_id)
            uow.session.add(
                RecommendationRequestRecord(
                    id=request.request_id,
                    tenant_id=tenant_id,
                    user_id=user_id,
                    trip_id=request.context.trip_id,
                    agent_run_id=valid_run_id,
                    query=request.query,
                    entity_type=request.entity_type,
                    pack_id=request.pack_id or "",
                    pack_version=request.pack_version or 1,
                    ranking_strategy="",
                    ranking_version="",
                    status="running",
                    context_snapshot=_durable_context_snapshot(request.context),
                    taste_evidence_keys=list(taste_evidence_keys)[:20],
                    data_provenance={
                        "source": "recommendation_pipeline",
                        "policy": request.policy,
                        "provider_call_budget": request.provider_call_budget,
                        "sightseeing": request.sightseeing.model_dump()
                        if request.sightseeing
                        else None,
                    },
                )
            )
            await uow.session.flush()
            uow.session.add(
                RecommendationEventRecord(
                    tenant_id=tenant_id,
                    recommendation_request_id=request.request_id,
                    user_id=user_id,
                    event_type="requested",
                    payload={"entity_type": request.entity_type},
                    data_provenance={"source": "recommendation_pipeline"},
                )
            )

    async def complete_request(
        self,
        tenant_id: UUID,
        user_id: UUID,
        request: RecommendationRequest,
        result: RecommendationResult,
    ) -> dict[tuple[str, str], UUID]:
        async with self._unit_of_work_factory() as uow:
            row = await uow.session.scalar(
                select(RecommendationRequestRecord).where(
                    RecommendationRequestRecord.tenant_id == tenant_id,
                    RecommendationRequestRecord.id == request.request_id,
                    RecommendationRequestRecord.user_id == user_id,
                )
            )
            if row is None:
                return {}
            if row.status != "running":
                candidates = (
                    await uow.session.scalars(
                        select(RecommendationCandidateRecord).where(
                            RecommendationCandidateRecord.tenant_id == tenant_id,
                            RecommendationCandidateRecord.recommendation_request_id
                            == request.request_id,
                        )
                    )
                ).all()
                canonical_places = {
                    (candidate.provider, candidate.provider_id): candidate.canonical_place_id
                    for candidate in candidates
                    if candidate.provider_id and candidate.canonical_place_id
                }
                identities = (
                    await uow.session.scalars(
                        select(PlaceExternalIdentity).where(
                            PlaceExternalIdentity.tenant_id == tenant_id,
                            PlaceExternalIdentity.place_id.in_(
                                {
                                    candidate.canonical_place_id
                                    for candidate in candidates
                                    if candidate.canonical_place_id
                                }
                            ),
                        )
                    )
                ).all()
                return _include_external_identities(canonical_places, identities)
            row.pack_id = result.pack_id
            row.pack_version = result.pack_version
            row.ranking_strategy = result.ranking_strategy
            row.ranking_version = result.ranking_version
            row.status = "completed" if result.results else "no_verified_sources"
            row.retrieved_count = result.retrieved_count
            row.filtered_count = result.filtered_count
            row.filter_reasons = dict(result.filter_reasons)
            row.data_provenance = {
                **(row.data_provenance or {}),
                "policy": result.policy,
                "policy_version": result.policy_version,
                "feature_version": result.feature_version,
                "ranking_profile": result.ranking_profile,
                "provider_calls": result.provider_calls,
                "provider_failures": result.provider_failures,
                "provider_latency_ms": result.provider_latency_ms,
                "provider_cache_hit": result.provider_cache_hit,
                "provider_estimated_cost": result.provider_estimated_cost,
            }
            canonical_places = {}
            for evaluation in result.candidate_evaluations:
                canonical_place_id = await _upsert_canonical_place(
                    uow.session,
                    tenant_id,
                    evaluation.place,
                    evaluation.assessment,
                    policy_id=result.policy,
                    policy_version=result.policy_version,
                    feature_version=result.feature_version,
                    provider_evidence=evaluation.evidence,
                )
                if evaluation.place.provider_id:
                    canonical_places[(evaluation.place.provider, evaluation.place.provider_id)] = (
                        canonical_place_id
                    )
                candidate = RecommendationCandidateRecord(
                    tenant_id=tenant_id,
                    recommendation_request_id=request.request_id,
                    provider=evaluation.place.provider,
                    provider_id=evaluation.place.provider_id,
                    entity_type=evaluation.place.entity_type,
                    canonical_place_id=canonical_place_id,
                    retrieval_position=evaluation.retrieval_position,
                    passed_filters=evaluation.passed_filters,
                    filter_reason=evaluation.filter_reason,
                    rank_position=evaluation.rank_position,
                    score=_decimal(evaluation.score),
                    place_snapshot=_place_snapshot(evaluation.place),
                    data_provenance={
                        "source": "normalized_provider",
                        "assessment": evaluation.assessment.model_dump(mode="json")
                        if evaluation.assessment
                        else None,
                        "reasons": evaluation.reasons,
                        "evidence_count": len(evaluation.evidence),
                    },
                )
                uow.session.add(candidate)
                await uow.session.flush()
                for feature in evaluation.contributions:
                    uow.session.add(
                        RecommendationFeatureRecord(
                            tenant_id=tenant_id,
                            candidate_id=candidate.id,
                            feature_name=feature.name,
                            raw_value=_decimal(feature.raw_value),
                            normalized_value=Decimal(str(feature.normalized_value)),
                            weight=Decimal(str(feature.weight)),
                            contribution=Decimal(str(feature.contribution)),
                            explanation=feature.explanation,
                        )
                    )
            if canonical_places:
                identities = (
                    await uow.session.scalars(
                        select(PlaceExternalIdentity).where(
                            PlaceExternalIdentity.tenant_id == tenant_id,
                            PlaceExternalIdentity.place_id.in_(set(canonical_places.values())),
                        )
                    )
                ).all()
                _include_external_identities(canonical_places, identities)
            uow.session.add(
                RecommendationEventRecord(
                    tenant_id=tenant_id,
                    recommendation_request_id=request.request_id,
                    user_id=user_id,
                    event_type="completed",
                    payload={
                        "status": row.status,
                        "retrieved_count": result.retrieved_count,
                        "filtered_count": result.filtered_count,
                        "ranked_count": len(result.results),
                        "provider_calls": result.provider_calls,
                        "provider_failures": result.provider_failures,
                        "provider_latency_ms": result.provider_latency_ms,
                        "provider_cache_hit": result.provider_cache_hit,
                        "provider_estimated_cost": result.provider_estimated_cost,
                    },
                    data_provenance={"source": "recommendation_pipeline"},
                )
            )
            return canonical_places

    async def fail_request(
        self,
        tenant_id: UUID,
        user_id: UUID,
        request_id: UUID,
        *,
        error_code: str,
    ) -> None:
        async with self._unit_of_work_factory() as uow:
            row = await uow.session.scalar(
                select(RecommendationRequestRecord).where(
                    RecommendationRequestRecord.tenant_id == tenant_id,
                    RecommendationRequestRecord.id == request_id,
                    RecommendationRequestRecord.user_id == user_id,
                )
            )
            if row is None or row.status != "running":
                return
            row.status = "failed"
            uow.session.add(
                RecommendationEventRecord(
                    tenant_id=tenant_id,
                    recommendation_request_id=request_id,
                    user_id=user_id,
                    event_type="failed",
                    payload={"error_code": error_code[:100]},
                    data_provenance={"source": "recommendation_pipeline"},
                )
            )

    async def record_event(
        self,
        tenant_id: UUID,
        user_id: UUID,
        request_id: UUID,
        event_type: str,
        *,
        candidate_id: UUID | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        if not event_type or len(event_type) > 64:
            raise ValueError("recommendation event type is invalid")
        async with self._unit_of_work_factory() as uow:
            request = await uow.session.scalar(
                select(RecommendationRequestRecord).where(
                    RecommendationRequestRecord.tenant_id == tenant_id,
                    RecommendationRequestRecord.id == request_id,
                    RecommendationRequestRecord.user_id == user_id,
                )
            )
            if request is None:
                return
            if candidate_id is not None:
                candidate = await uow.session.scalar(
                    select(RecommendationCandidateRecord).where(
                        RecommendationCandidateRecord.tenant_id == tenant_id,
                        RecommendationCandidateRecord.id == candidate_id,
                        RecommendationCandidateRecord.recommendation_request_id == request_id,
                    )
                )
                if candidate is None:
                    raise ValueError("recommendation candidate is outside request scope")
            uow.session.add(
                RecommendationEventRecord(
                    tenant_id=tenant_id,
                    recommendation_request_id=request_id,
                    candidate_id=candidate_id,
                    user_id=user_id,
                    event_type=event_type,
                    payload=dict(payload or {}),
                    data_provenance={"source": "user_or_agent_event"},
                )
            )

    @staticmethod
    async def _valid_run_id(session, tenant_id: UUID, user_id: UUID, value) -> UUID | None:
        if not value:
            return None
        try:
            run_id = value if isinstance(value, UUID) else UUID(str(value))
        except (TypeError, ValueError):
            return None
        row = await session.scalar(
            select(AgentRun).where(
                AgentRun.tenant_id == tenant_id,
                AgentRun.user_id == user_id,
                AgentRun.id == run_id,
            )
        )
        return row.id if row is not None else None


def _decimal(value: float | None) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


def _durable_context_snapshot(context) -> dict[str, Any]:
    """Keep replan intent, but never persist ephemeral execution location by default."""

    snapshot = context.model_dump(mode="json")
    snapshot.pop("execution", None)
    return snapshot


async def _upsert_canonical_place(
    session,
    tenant_id: UUID,
    place,
    assessment,
    *,
    policy_id: str,
    policy_version: int,
    feature_version: str,
    provider_evidence=(),
) -> UUID:
    """Persist a tenant-scoped identity plus derived score, never raw Google payloads."""

    identity = None
    if place.provider_id:
        identity = await session.scalar(
            select(PlaceExternalIdentity).where(
                PlaceExternalIdentity.tenant_id == tenant_id,
                PlaceExternalIdentity.provider == place.provider,
                PlaceExternalIdentity.provider_place_id == place.provider_id,
            )
        )
    if identity is not None:
        canonical = await session.scalar(
            select(PlaceRecord).where(
                PlaceRecord.tenant_id == tenant_id,
                PlaceRecord.id == identity.place_id,
            )
        )
        if canonical is None:
            raise ValueError("place identity points to a missing canonical place")
        identity.last_seen_at = datetime.now(UTC)
    else:
        normalized = normalize_name(place.name)
        primary_category = (place.categories[0] if place.categories else place.entity_type)[:100]
        incoming = CorpusPlace(
            external_id=place.provider_id or place.id,
            name=place.name,
            latitude=place.latitude,
            longitude=place.longitude,
            address=place.address,
            categories=tuple(place.categories),
            provider=place.provider,
        )
        candidate_rows = await _candidate_rows(session, tenant_id, incoming)
        match = _choose_match(incoming, candidate_rows)
        canonical = (
            next(
                (item for item in candidate_rows if item.id == match.place_id),
                None,
            )
            if match.place_id is not None and not match.ambiguous
            else None
        )
        if canonical is None:
            google_restricted = place.provider in {"google_places", "google_grounding"}
            canonical = PlaceRecord(
                tenant_id=tenant_id,
                canonical_name=place.name,
                normalized_name=normalized,
                latitude=None if google_restricted else place.latitude,
                longitude=None if google_restricted else place.longitude,
                address=None if google_restricted else place.address,
                primary_category=primary_category,
                category_hierarchy=list(place.categories[:10]),
                alternate_categories=list(place.categories[1:10]),
                website=None if google_restricted else place.website,
                phone=None if google_restricted else place.phone,
                operating_status=str(place.metadata.get("business_status") or "UNKNOWN")[:64],
                last_verified_at=datetime.now(UTC),
            )
            session.add(canonical)
            await session.flush()
            match_confidence = match.confidence if match.ambiguous else Decimal("0.8")
            matching_metadata = {
                "matching_method": "new_canonical_after_ambiguous"
                if match.ambiguous
                else "new_canonical",
                "ambiguous": match.ambiguous,
                "candidate_ids": [str(item) for item in match.candidate_ids],
            }
        else:
            match_confidence = match.confidence
            matching_metadata = {
                "matching_method": match.method,
                "ambiguous": False,
                "candidate_ids": [str(item) for item in match.candidate_ids],
            }
        if place.provider_id:
            await _attach_external_identity(
                session,
                tenant_id,
                canonical.id,
                place.provider,
                place.provider_id,
                retention="identifier_only"
                if place.provider in {"google_places", "google_grounding"}
                else "provider_normalized",
                match_confidence=match_confidence,
                metadata=matching_metadata,
            )
    google_place_id = str(place.metadata.get("google_place_id") or "").strip()
    if google_place_id and place.provider != "google_places":
        await _attach_external_identity(
            session,
            tenant_id,
            canonical.id,
            "google_places",
            google_place_id,
            retention="identifier_only",
        )
    if assessment is not None:
        now = datetime.now(UTC)
        session.add(
            PlaceEvidenceRecord(
                tenant_id=tenant_id,
                place_id=canonical.id,
                source_type="vayca_derived",
                source_name="recommendation_engine",
                signal_type="GLOBAL_QUALITY",
                value_json={
                    "quality": assessment.global_quality_score,
                    "confidence": assessment.recommendation_confidence,
                },
                normalized_value=Decimal(str(assessment.global_quality_score)),
                observed_at=now,
                expires_at=evidence_expires_at(
                    "recommendation_engine", "GLOBAL_QUALITY", place.entity_type, now
                ),
                reliability_weight=Decimal("1.0"),
                metadata_json={"policy": policy_id, "policy_version": policy_version},
            )
        )
        score = await session.scalar(
            select(PlaceScoreRecord).where(
                PlaceScoreRecord.tenant_id == tenant_id,
                PlaceScoreRecord.place_id == canonical.id,
                PlaceScoreRecord.policy_id == policy_id,
                PlaceScoreRecord.policy_version == policy_version,
            )
        )
        values = {
            "feature_version": feature_version,
            "tier": assessment.tier.value,
            "global_quality_score": Decimal(str(assessment.global_quality_score)),
            "recommendation_confidence": Decimal(str(assessment.recommendation_confidence)),
            "score_components": assessment.model_dump(mode="json"),
            "calculated_at": now,
        }
        if score is None:
            session.add(
                PlaceScoreRecord(
                    tenant_id=tenant_id,
                    place_id=canonical.id,
                    policy_id=policy_id,
                    policy_version=policy_version,
                    **values,
                )
            )
        else:
            for key, value in values.items():
                setattr(score, key, value)
        await session.flush()
    for evidence in provider_evidence:
        session.add(
            PlaceEvidenceRecord(
                tenant_id=tenant_id,
                place_id=canonical.id,
                source_type=evidence.source_type,
                source_name=evidence.source_name,
                signal_type=evidence.signal_type,
                value_json=evidence.value,
                normalized_value=_decimal(evidence.normalized_value),
                observed_at=evidence.observed_at,
                expires_at=evidence.expires_at,
                reliability_weight=Decimal(str(evidence.reliability_weight)),
                metadata_json={"retention": "normalized", **evidence.metadata},
            )
        )
    if provider_evidence:
        await session.flush()
    return canonical.id


async def _attach_external_identity(
    session,
    tenant_id: UUID,
    place_id: UUID,
    provider: str,
    provider_place_id: str,
    *,
    retention: str,
    match_confidence: Decimal = Decimal("1.0"),
    metadata: Mapping[str, Any] | None = None,
) -> None:
    identity = await session.scalar(
        select(PlaceExternalIdentity).where(
            PlaceExternalIdentity.tenant_id == tenant_id,
            PlaceExternalIdentity.provider == provider,
            PlaceExternalIdentity.provider_place_id == provider_place_id,
        )
    )
    if identity is not None:
        if identity.place_id == place_id:
            identity.last_seen_at = datetime.now(UTC)
        return
    session.add(
        PlaceExternalIdentity(
            tenant_id=tenant_id,
            place_id=place_id,
            provider=provider,
            provider_place_id=provider_place_id,
            match_confidence=match_confidence,
            metadata_json={"retention": retention, **dict(metadata or {})},
        )
    )
    await session.flush()


def _place_snapshot(place) -> dict[str, Any]:
    """Keep provider identifiers, not restricted Google Places payloads."""

    if place.provider in {"google_places", "google_grounding"}:
        return {
            "id": place.id,
            "provider": place.provider,
            "provider_id": place.provider_id,
            "entity_type": place.entity_type,
            "retention": "identifier_only",
        }
    return place.model_dump(mode="json")
