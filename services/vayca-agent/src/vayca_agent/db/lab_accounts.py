"""Lab identities are separate from traveler users and trip access."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from .models import Base, UUIDMixin


class LabWorkspace(UUIDMixin, Base):
    __tablename__ = "lab_workspaces"
    name: Mapped[str] = mapped_column(String(120), default="VAYCA Lab")
    model: Mapped[str] = mapped_column(String(120), default="openai:gpt-4o-mini")


class LabMember(UUIDMixin, Base):
    __tablename__ = "lab_members"
    __table_args__ = (
        UniqueConstraint("workspace_id", "email"),
        CheckConstraint("role IN ('owner', 'member')"),
    )
    workspace_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("lab_workspaces.id"), index=True
    )
    email: Mapped[str] = mapped_column(String(254))
    role: Mapped[str] = mapped_column(String(16), default="member")
    password_hash: Mapped[str | None] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class LabLoginSession(UUIDMixin, Base):
    __tablename__ = "lab_login_sessions"
    member_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("lab_members.id"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LabPasswordChallenge(UUIDMixin, Base):
    __tablename__ = "lab_password_challenges"
    member_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("lab_members.id"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LabLoginAttempt(UUIDMixin, Base):
    __tablename__ = "lab_login_attempts"
    identity_hash: Mapped[str] = mapped_column(String(64), index=True)
