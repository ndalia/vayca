"""Durable, tenant-scoped recommendation provenance."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select

from vayca_agent.db.models import (
    AgentRun,
    RecommendationCandidateRecord,
    RecommendationEventRecord,
    RecommendationFeatureRecord,
    RecommendationRequestRecord,
)
from vayca_agent.recommendation.models import RecommendationRequest, RecommendationResult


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
                    context_snapshot=request.context.model_dump(mode="json"),
                    taste_evidence_keys=list(taste_evidence_keys)[:20],
                    data_provenance={"source": "recommendation_pipeline"},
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
    ) -> None:
        async with self._unit_of_work_factory() as uow:
            row = await uow.session.scalar(
                select(RecommendationRequestRecord).where(
                    RecommendationRequestRecord.tenant_id == tenant_id,
                    RecommendationRequestRecord.id == request.request_id,
                    RecommendationRequestRecord.user_id == user_id,
                )
            )
            if row is None or row.status != "running":
                return
            row.pack_id = result.pack_id
            row.pack_version = result.pack_version
            row.ranking_strategy = result.ranking_strategy
            row.ranking_version = result.ranking_version
            row.status = "completed" if result.results else "no_verified_sources"
            row.retrieved_count = result.retrieved_count
            row.filtered_count = result.filtered_count
            row.filter_reasons = dict(result.filter_reasons)
            for evaluation in result.candidate_evaluations:
                candidate = RecommendationCandidateRecord(
                    tenant_id=tenant_id,
                    recommendation_request_id=request.request_id,
                    provider=evaluation.place.provider,
                    provider_id=evaluation.place.provider_id,
                    entity_type=evaluation.place.entity_type,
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
                    },
                    data_provenance={"source": "recommendation_pipeline"},
                )
            )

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


def _place_snapshot(place) -> dict[str, Any]:
    """Keep provider identifiers, not restricted Google Places payloads."""

    if place.provider == "google_places":
        return {
            "id": place.id,
            "provider": place.provider,
            "provider_id": place.provider_id,
            "entity_type": place.entity_type,
            "retention": "identifier_only",
        }
    return place.model_dump(mode="json")
