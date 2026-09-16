"""Durable hosted Lab runs; DDL is owned by the parent Lab migration."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Numeric, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from . import lab_scenarios as _lab_scenarios  # noqa: F401  # register the FK target in metadata
from .models import JSON_TYPE, Base, UUIDMixin


class LabRun(UUIDMixin, Base):
    __tablename__ = "lab_runs"
    __table_args__ = (
        CheckConstraint("visibility IN ('personal', 'team')", name="lab_run_visibility"),
        CheckConstraint("kind IN ('planning', 'replanning', 'batch')", name="lab_run_kind"),
        CheckConstraint("mode IN ('live', 'offline')", name="lab_run_mode"),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'skipped', 'timeout', "
            "'interrupted', 'invalid_fixture')",
            name="lab_run_status",
        ),
        CheckConstraint("reservation_usd >= 0", name="lab_run_reservation_nonnegative"),
        Index("ix_lab_runs_queue", "status", "created_at", "id"),
        Index("ix_lab_runs_workspace_owner", "workspace_id", "owner_id", "created_at"),
        Index("ix_lab_runs_admission_date", "admission_date"),
        Index("ix_lab_runs_session", "session_id", "status"),
        Index("ix_lab_runs_scenario_version", "scenario_version_id"),
    )

    workspace_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("lab_workspaces.id"), nullable=False
    )
    owner_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("lab_members.id"), nullable=False)
    scenario_version_id: Mapped[UUID | None] = mapped_column(
        Uuid,
        ForeignKey(
            "lab_scenario_versions.id",
            name="fk_lab_runs_scenario_version",
            ondelete="RESTRICT",
            use_alter=True,
        ),
        nullable=True,
    )
    visibility: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    configuration: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    artifacts: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False, default=dict)
    session_id: Mapped[UUID | None] = mapped_column(Uuid)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(Uuid)
    admission_date: Mapped[date | None] = mapped_column(Date)
    reservation_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False, default=0)
