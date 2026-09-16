"""Authorization, validation, and persistence for immutable Lab scenarios."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select

from vayca_agent.db.lab_runs import LabRun
from vayca_agent.db.lab_scenarios import LabScenarioVersion
from vayca_agent.lab.models import Scenario
from vayca_agent.lab.scenario import FixtureValidationError, validate_scenario
from vayca_agent.lab.trace import json_safe


def normalize_scenario(value: Scenario | Mapping[str, Any]) -> tuple[Scenario, dict[str, Any]]:
    """Validate once and return the canonical JSON-safe scenario snapshot."""

    scenario = value if isinstance(value, Scenario) else Scenario.model_validate(value)
    validate_scenario(scenario)
    return scenario, scenario.model_dump(mode="json")


def scenario_fingerprint(value: Scenario | Mapping[str, Any]) -> str:
    _, payload = normalize_scenario(value)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _view(row: LabScenarioVersion) -> dict[str, Any]:
    return {
        key: json_safe(getattr(row, key))
        for key in (
            "id",
            "workspace_id",
            "owner_id",
            "visibility",
            "title",
            "scenario",
            "fingerprint",
            "version",
            "source_run_id",
            "created_at",
            "updated_at",
        )
    }


def _can_read(row: LabScenarioVersion, *, member_id: UUID, role: str) -> bool:
    return role == "owner" or row.owner_id == member_id or row.visibility == "team"


def _run_can_read(row: LabRun, *, member_id: UUID, role: str) -> bool:
    return role == "owner" or row.owner_id == member_id or row.visibility == "team"


class LabScenarioVersions:
    def __init__(self, session_factory: Any) -> None:
        self.session_factory = session_factory

    async def list_versions(
        self,
        *,
        workspace_id: UUID,
        member_id: UUID,
        role: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be 1–100")
        query = select(LabScenarioVersion).where(LabScenarioVersion.workspace_id == workspace_id)
        if role != "owner":
            query = query.where(
                or_(
                    LabScenarioVersion.owner_id == member_id,
                    LabScenarioVersion.visibility == "team",
                )
            )
        async with self.session_factory() as session:
            rows = await session.scalars(
                query.order_by(
                    LabScenarioVersion.created_at.desc(), LabScenarioVersion.id.desc()
                ).limit(limit)
            )
            return [_view(row) for row in rows]

    async def get_version(
        self,
        *,
        workspace_id: UUID,
        member_id: UUID,
        role: str,
        version_id: UUID,
    ) -> dict[str, Any] | None:
        async with self.session_factory() as session:
            row = await session.scalar(
                select(LabScenarioVersion).where(
                    LabScenarioVersion.workspace_id == workspace_id,
                    LabScenarioVersion.id == version_id,
                )
            )
            if row is None or not _can_read(row, member_id=member_id, role=role):
                return None
            return _view(row)

    async def create_version(
        self,
        *,
        workspace_id: UUID,
        owner_id: UUID,
        role: str,
        title: str,
        scenario: Mapping[str, Any],
        source_run_id: UUID | None = None,
        visibility: str = "personal",
    ) -> dict[str, Any]:
        title = title.strip()
        if not title:
            raise ValueError("title must not be empty")
        if visibility not in {"personal", "team"}:
            raise ValueError("invalid visibility")
        try:
            parsed, payload = normalize_scenario(scenario)
        except (FixtureValidationError, ValueError) as exc:
            raise ValueError("scenario is invalid") from exc
        fingerprint = scenario_fingerprint(parsed)
        async with self.session_factory() as session, session.begin():
            source = None
            if source_run_id is not None:
                source = await session.scalar(
                    select(LabRun).where(
                        LabRun.workspace_id == workspace_id,
                        LabRun.id == source_run_id,
                    )
                )
                if source is None or not _run_can_read(source, member_id=owner_id, role=role):
                    raise PermissionError("source run is not accessible")
                if source.status in {"queued", "running"}:
                    raise ValueError("wait for the source run to finish before saving its fixture")
                source_payload = source.artifacts.get("scenario")
                if not isinstance(source_payload, Mapping):
                    raise ValueError("source run has no scenario snapshot")
                try:
                    source_fingerprint = scenario_fingerprint(source_payload)
                except ValueError as exc:
                    raise ValueError("source run has an invalid scenario snapshot") from exc
                if source_fingerprint != fingerprint:
                    raise ValueError("scenario does not match the source run snapshot")
                visibility = source.visibility
            row = LabScenarioVersion(
                workspace_id=workspace_id,
                owner_id=owner_id,
                visibility=visibility,
                title=title,
                scenario=payload,
                fingerprint=fingerprint,
                version=parsed.scenario_version,
                source_run_id=source_run_id,
            )
            session.add(row)
            await session.flush()
            return _view(row)

    async def create_from_run(
        self,
        *,
        workspace_id: UUID,
        owner_id: UUID,
        role: str,
        run_id: UUID,
        title: str,
    ) -> dict[str, Any]:
        async with self.session_factory() as session:
            source = await session.scalar(
                select(LabRun).where(
                    LabRun.workspace_id == workspace_id,
                    LabRun.id == run_id,
                )
            )
            if source is None or not _run_can_read(source, member_id=owner_id, role=role):
                raise PermissionError("source run is not accessible")
            if source.status in {"queued", "running"}:
                raise ValueError("wait for the source run to finish before saving its fixture")
            scenario = source.artifacts.get("scenario")
            if not isinstance(scenario, Mapping):
                raise ValueError("run has no single scenario fixture")
        return await self.create_version(
            workspace_id=workspace_id,
            owner_id=owner_id,
            role=role,
            title=title,
            scenario=scenario,
            source_run_id=run_id,
            visibility="personal",
        )


__all__ = [
    "LabScenarioVersions",
    "normalize_scenario",
    "scenario_fingerprint",
]
