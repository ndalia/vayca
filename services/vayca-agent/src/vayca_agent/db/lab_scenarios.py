"""Immutable, workspace-scoped saved Lab scenario versions."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from .models import JSON_TYPE, Base, UUIDMixin


class LabScenarioVersion(UUIDMixin, Base):
    __tablename__ = "lab_scenario_versions"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('personal', 'team')", name="lab_scenario_version_visibility"
        ),
        Index("ix_lab_scenario_versions_workspace_owner", "workspace_id", "owner_id", "created_at"),
        Index("ix_lab_scenario_versions_workspace_fingerprint", "workspace_id", "fingerprint"),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("lab_workspaces.id"), nullable=False
    )
    owner_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("lab_members.id"), nullable=False)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="personal")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    scenario: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(40), nullable=False)
    source_run_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "lab_runs.id",
            name="fk_lab_scenario_versions_source_run",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
