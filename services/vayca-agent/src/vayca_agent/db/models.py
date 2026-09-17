"""SQLAlchemy models for the tenant-scoped VAYCA application state.

LangGraph checkpoint tables are intentionally not part of this metadata.  They
are created by ``AsyncPostgresSaver.setup`` in :mod:`vayca_agent.db.checkpoints`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import JSON

from vayca_agent.domain.enums import (
    ActionType,
    ApprovalStatus,
    Channel,
    DependencyType,
    EventProcessingStatus,
    ExecutionStatus,
    TripItemKind,
    TripStatus,
)

JSON_TYPE = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _enum_type(enum_class: type[StrEnum], length: int = 64) -> SAEnum:
    return SAEnum(
        enum_class,
        values_callable=lambda values: [member.value for member in values],
        native_enum=False,
        create_constraint=True,
        validate_strings=True,
        length=length,
    )


class Base(DeclarativeBase):
    """Declarative base for application tables only."""


class UUIDMixin:
    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
        nullable=False,
    )


class TenantMixin:
    tenant_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class Tenant(UUIDMixin, Base):
    __tablename__ = "tenants"
    __table_args__ = (UniqueConstraint("slug", name="uq_tenants_slug"),)

    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"
    __table_args__ = (CheckConstraint("role IN ('inbox','delivery','monitor')"),)

    tenant_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True
    )
    role: Mapped[str] = mapped_column(String(16), primary_key=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class User(UUIDMixin, TenantMixin, Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_id", "id", name="uq_users_tenant_id_id"),)

    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    timezone: Mapped[str] = mapped_column(String(100), nullable=False, default="UTC")
    home_airport: Mapped[str | None] = mapped_column(String(3), nullable=True)


class ChannelLinkChallenge(UUIDMixin, TenantMixin, Base):
    __tablename__ = "channel_link_challenges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    expected_phone: Mapped[str] = mapped_column(String(15), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ChannelIdentity(UUIDMixin, TenantMixin, Base):
    __tablename__ = "channel_identities"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "provider",
            "channel",
            "external_identity",
            name="uq_channel_identities_external",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_channel_identities_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_channel_identities_user_tenant",
        ),
    )

    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    channel: Mapped[Channel] = mapped_column(_enum_type(Channel, 32), nullable=False)
    external_identity: Mapped[str] = mapped_column(String(500), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class Conversation(UUIDMixin, TenantMixin, Base):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "provider",
            "channel",
            "owner_user_id",
            "external_thread_id",
            name="uq_conversations_external_thread",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_conversations_owner_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "channel_identity_id"],
            ["channel_identities.tenant_id", "channel_identities.id"],
            ondelete="RESTRICT",
            name="fk_conversations_channel_identity_tenant",
        ),
        Index("ix_conversations_tenant_updated", "tenant_id", "updated_at"),
    )

    owner_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    channel_identity_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(100), nullable=False, default="internal")
    channel: Mapped[Channel] = mapped_column(
        _enum_type(Channel, 32), nullable=False, default=Channel.TEST
    )
    external_thread_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ConversationParticipant(UUIDMixin, TenantMixin, Base):
    __tablename__ = "conversation_participants"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "conversation_id",
            "user_id",
            "external_identity",
            name="uq_conversation_participants_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_conversation_participants_conversation_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_conversation_participants_user_tenant",
        ),
        CheckConstraint(
            "user_id IS NOT NULL OR external_identity IS NOT NULL",
            name="ck_conversation_participants_identity",
        ),
    )

    conversation_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    external_identity: Mapped[str | None] = mapped_column(String(500), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="participant")
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class Message(UUIDMixin, TenantMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "provider", "external_message_id", name="uq_messages_external_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            ["conversations.tenant_id", "conversations.id"],
            ondelete="CASCADE",
            name="fk_messages_conversation_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "sender_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_messages_sender_tenant",
        ),
        Index("ix_messages_conversation_occurred", "tenant_id", "conversation_id", "occurred_at"),
    )

    conversation_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    sender_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    direction: Mapped[str] = mapped_column(String(16), nullable=False, default="inbound")
    provider: Mapped[str] = mapped_column(String(100), nullable=False, default="internal")
    channel: Mapped[Channel] = mapped_column(
        _enum_type(Channel, 32), nullable=False, default=Channel.TEST
    )
    external_message_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    external_thread_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    sender: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    recipients: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON_TYPE, default=list, nullable=False
    )
    reply_to_external_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )


class SharedSpace(UUIDMixin, TenantMixin, Base):
    """Tenant-owned scope for the first shared-context slice."""

    __tablename__ = "shared_spaces"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_shared_spaces_tenant_id_id"),
        CheckConstraint("type = 'trip'", name="ck_shared_spaces_type_trip"),
        CheckConstraint("visibility = 'private'", name="ck_shared_spaces_visibility_private"),
    )

    type: Mapped[str] = mapped_column(String(32), nullable=False, default="trip")
    visibility: Mapped[str] = mapped_column(String(32), nullable=False, default="private")


class Trip(UUIDMixin, TenantMixin, Base):
    __tablename__ = "trips"

    owner_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    shared_space_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    destination: Mapped[str | None] = mapped_column(String(300), nullable=True)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date] = mapped_column(Date, nullable=False)
    timezone: Mapped[str] = mapped_column(String(100), nullable=False, default="UTC")
    status: Mapped[TripStatus] = mapped_column(
        _enum_type(TripStatus, 32), nullable=False, default=TripStatus.PLANNED
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_trips_tenant_id_id"),
        UniqueConstraint("tenant_id", "shared_space_id", name="uq_trips_shared_space"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_trips_owner_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "shared_space_id"],
            ["shared_spaces.tenant_id", "shared_spaces.id"],
            ondelete="RESTRICT",
            name="fk_trips_shared_space_tenant",
        ),
        CheckConstraint("ends_on >= starts_on", name="ck_trips_date_window"),
        Index("ix_trips_tenant_dates", "tenant_id", "starts_on", "ends_on"),
    )


class VisionBoard(UUIDMixin, TenantMixin, Base):
    """An undated, private collection of travel inspiration."""

    __tablename__ = "vision_boards"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_vision_boards_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "owner_user_id",
            "normalized_name",
            name="uq_vision_boards_owner_name",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_vision_boards_owner_tenant",
        ),
        CheckConstraint(
            "status IN ('active','archived')",
            name="ck_vision_boards_status",
        ),
        Index("ix_vision_boards_owner_updated", "tenant_id", "owner_user_id", "updated_at"),
    )

    owner_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False)
    destination: Mapped[str | None] = mapped_column(String(300), nullable=True)
    description: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)


class VisionBoardItem(UUIDMixin, TenantMixin, Base):
    """One undated idea saved to a private vision board."""

    __tablename__ = "vision_board_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_vision_board_items_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "board_id",
            "source_url",
            name="uq_vision_board_items_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "board_id"],
            ["vision_boards.tenant_id", "vision_boards.id"],
            ondelete="CASCADE",
            name="fk_vision_board_items_board_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "canonical_place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="SET NULL",
            name="fk_vision_board_items_place_tenant",
        ),
        CheckConstraint("position >= 0", name="ck_vision_board_items_position"),
        Index("ix_vision_board_items_board_position", "tenant_id", "board_id", "position"),
    )

    board_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    source_type: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    location: Mapped[str | None] = mapped_column(String(500), nullable=True)
    note: Mapped[str] = mapped_column(String(2000), default="", nullable=False)
    preview_image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    canonical_place_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class TripMember(UUIDMixin, TenantMixin, Base):
    __tablename__ = "trip_members"
    __table_args__ = (
        UniqueConstraint("tenant_id", "trip_id", "user_id", name="uq_trip_membership"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_members_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_trip_members_user_tenant",
        ),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="member")


class TripTraveler(UUIDMixin, TenantMixin, Base):
    """A named traveler who may not have a VAYCA user account."""

    __tablename__ = "trip_travelers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "trip_id", "normalized_name", name="uq_trip_travelers_name"),
        UniqueConstraint("tenant_id", "trip_id", "id", name="uq_trip_travelers_tenant_trip_id"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_travelers_trip_tenant",
        ),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class TripItem(UUIDMixin, TenantMixin, Base):
    __tablename__ = "trip_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_trip_items_tenant_id_id"),
        UniqueConstraint("tenant_id", "trip_id", "id", name="uq_trip_items_tenant_trip_id"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_items_trip_tenant",
        ),
        CheckConstraint(
            "ends_at IS NULL OR starts_at IS NULL OR ends_at >= starts_at",
            name="ck_trip_items_date_window",
        ),
        Index("ix_trip_items_trip_starts", "tenant_id", "trip_id", "starts_at"),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    kind: Mapped[TripItemKind] = mapped_column(_enum_type(TripItemKind, 32), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    timezone: Mapped[str | None] = mapped_column(String(100), nullable=True)
    location: Mapped[str | None] = mapped_column(String(500), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    confirmation_code: Mapped[str | None] = mapped_column(String(200), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class TripItemTraveler(UUIDMixin, TenantMixin, Base):
    """Evidence-bound assignment of one traveler to one itinerary item."""

    __tablename__ = "trip_item_travelers"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "trip_id",
            "trip_item_id",
            "traveler_id",
            name="uq_trip_item_travelers_assignment",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id", "trip_item_id"],
            ["trip_items.tenant_id", "trip_items.trip_id", "trip_items.id"],
            ondelete="CASCADE",
            name="fk_trip_item_travelers_item_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id", "traveler_id"],
            ["trip_travelers.tenant_id", "trip_travelers.trip_id", "trip_travelers.id"],
            ondelete="CASCADE",
            name="fk_trip_item_travelers_traveler_tenant",
        ),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    trip_item_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    traveler_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, default="passenger")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class TripDependency(UUIDMixin, TenantMixin, Base):
    __tablename__ = "trip_dependencies"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "trip_id",
            "source_item_id",
            "target_item_id",
            "relationship",
            name="uq_trip_dependencies_edge",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_dependencies_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_item_id"],
            ["trip_items.tenant_id", "trip_items.id"],
            ondelete="CASCADE",
            name="fk_trip_dependencies_source_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "target_item_id"],
            ["trip_items.tenant_id", "trip_items.id"],
            ondelete="CASCADE",
            name="fk_trip_dependencies_target_tenant",
        ),
        CheckConstraint(
            "buffer_minutes IS NULL OR buffer_minutes >= 0",
            name="ck_trip_dependencies_buffer",
        ),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_item_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    target_item_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    relationship: Mapped[DependencyType] = mapped_column(
        _enum_type(DependencyType, 32), nullable=False
    )
    buffer_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Preference(UUIDMixin, TenantMixin, Base):
    __tablename__ = "preferences"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "preference_key", name="uq_preferences_key"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_preferences_user_tenant",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    preference_key: Mapped[str] = mapped_column(String(100), nullable=False)
    value: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    source: Mapped[str | None] = mapped_column(String(100), nullable=True)


class TravelPolicy(UUIDMixin, TenantMixin, Base):
    __tablename__ = "travel_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "name", name="uq_travel_policies_name"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_travel_policies_user_tenant",
        ),
    )

    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    rules: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class PhotoBatch(UUIDMixin, TenantMixin, Base):
    __tablename__ = "photo_batches"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="RESTRICT"
        ),
        CheckConstraint("status IN ('open','queued','completed')"),
        Index("ix_photo_batches_due", "tenant_id", "status", "ready_at"),
        Index(
            "uq_photo_batches_open",
            "batch_key",
            unique=True,
            postgresql_where=text("status = 'open'"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    batch_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="open", nullable=False)
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # ponytail: short quiet-window batches use JSON membership; normalize for bulk imports.
    work_ids: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)


class InboundWork(UUIDMixin, TenantMixin, Base):
    __tablename__ = "inbound_work"
    __table_args__ = (
        UniqueConstraint("tenant_id", "provider", "webhook_id"),
        UniqueConstraint("tenant_id", "id", name="uq_inbound_work_tenant_id"),
        UniqueConstraint("tenant_id", "user_id", "source_key", name="uq_inbound_work_source"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="RESTRICT"
        ),
        CheckConstraint("status IN ('pending','running','completed','review','failed')"),
        CheckConstraint("stage IN ('received','acting','reply_queued')"),
        Index("ix_inbound_work_due", "tenant_id", "status", "available_at"),
        Index("ix_inbound_work_owner", "tenant_id", "user_id", "status", "created_at", "id"),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    webhook_id: Mapped[str] = mapped_column(String(300), nullable=False)
    source_key: Mapped[str | None] = mapped_column(String(64))
    envelope: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)
    thread_id: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    stage: Mapped[str] = mapped_column(String(32), default="received", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    result: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(100))


class OutboundDelivery(UUIDMixin, TenantMixin, Base):
    __tablename__ = "outbound_deliveries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "provider", "dedupe_key"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"], ["users.tenant_id", "users.id"], ondelete="RESTRICT"
        ),
        CheckConstraint(
            "status IN ('pending','sending','retry','accepted','delivered','read',"
            "'failed','unknown','expired')"
        ),
        Index("ix_outbound_deliveries_due", "tenant_id", "status", "available_at"),
    )

    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    external_message_id: Mapped[str | None] = mapped_column(String(300), index=True)
    last_error_code: Mapped[str | None] = mapped_column(String(100))


class WebhookEvent(UUIDMixin, TenantMixin, Base):
    __tablename__ = "webhook_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "provider", "webhook_id", name="uq_webhook_events_delivery"),
        Index("ix_webhook_events_status", "tenant_id", "processing_status"),
        ForeignKeyConstraint(
            ["tenant_id", "work_id"],
            ["inbound_work.tenant_id", "inbound_work.id"],
            ondelete="RESTRICT",
            name="fk_webhook_events_work_tenant",
        ),
        Index("ix_webhook_events_work", "tenant_id", "work_id"),
    )

    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    work_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    webhook_id: Mapped[str] = mapped_column(String(300), nullable=False)
    event_type: Mapped[str | None] = mapped_column(String(200), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    processing_status: Mapped[EventProcessingStatus] = mapped_column(
        _enum_type(EventProcessingStatus, 32),
        nullable=False,
        default=EventProcessingStatus.RECEIVED,
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(String(10_000), nullable=True)


class ExternalEvent(UUIDMixin, TenantMixin, Base):
    __tablename__ = "external_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_external_events_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_provider",
            "external_event_id",
            name="uq_external_events_provider_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="RESTRICT",
            name="fk_external_events_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_external_events_user_tenant",
        ),
        Index("ix_external_events_processing", "tenant_id", "processing_status", "received_at"),
    )

    trip_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    event_type: Mapped[str] = mapped_column(String(200), nullable=False)
    source_provider: Mapped[str] = mapped_column(String(100), nullable=False)
    external_event_id: Mapped[str] = mapped_column(String(300), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    processing_status: Mapped[EventProcessingStatus] = mapped_column(
        _enum_type(EventProcessingStatus, 32),
        nullable=False,
        default=EventProcessingStatus.RECEIVED,
    )
    graph_thread_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(String(10_000), nullable=True)


class ProposedAction(UUIDMixin, TenantMixin, Base):
    __tablename__ = "proposed_actions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_proposed_actions_tenant_id_id"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_proposed_actions_idempotency"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_proposed_actions_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "target_item_id"],
            ["trip_items.tenant_id", "trip_items.id"],
            ondelete="RESTRICT",
            name="fk_proposed_actions_item_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "triggering_event_id"],
            ["external_events.tenant_id", "external_events.id"],
            ondelete="RESTRICT",
            name="fk_proposed_actions_event_tenant",
        ),
        Index("ix_proposed_actions_trip_created", "tenant_id", "trip_id", "created_at"),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    action_type: Mapped[ActionType] = mapped_column(_enum_type(ActionType, 64), nullable=False)
    target_item_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    triggering_event_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False, default="")
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    idempotency_key: Mapped[str] = mapped_column(String(300), nullable=False)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    reversible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="proposed", server_default=text("'proposed'")
    )


class Approval(UUIDMixin, TenantMixin, Base):
    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "proposed_action_id", name="uq_approvals_action"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_approvals_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "proposed_action_id"],
            ["proposed_actions.tenant_id", "proposed_actions.id"],
            ondelete="CASCADE",
            name="fk_approvals_action_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requested_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_approvals_requested_by_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "responded_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_approvals_responded_by_tenant",
        ),
        Index("ix_approvals_pending", "tenant_id", "status", "requested_at"),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    proposed_action_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    graph_thread_id: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=text("''")
    )
    requested_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    status: Mapped[ApprovalStatus] = mapped_column(
        _enum_type(ApprovalStatus, 32), nullable=False, default=ApprovalStatus.PENDING
    )
    response: Mapped[str | None] = mapped_column(Text, nullable=True)
    responded_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExecutionRecord(UUIDMixin, TenantMixin, Base):
    __tablename__ = "execution_records"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_execution_records_idempotency"),
        ForeignKeyConstraint(
            ["tenant_id", "proposed_action_id"],
            ["proposed_actions.tenant_id", "proposed_actions.id"],
            ondelete="CASCADE",
            name="fk_execution_records_action_tenant",
        ),
        Index("ix_execution_records_action", "tenant_id", "proposed_action_id"),
    )

    proposed_action_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[ExecutionStatus] = mapped_column(
        _enum_type(ExecutionStatus, 32), nullable=False, default=ExecutionStatus.PENDING
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_reference: Mapped[str | None] = mapped_column(String(500), nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class AuditLog(UUIDMixin, TenantMixin, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "actor_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_audit_logs_actor_tenant",
        ),
        Index("ix_audit_logs_entity", "tenant_id", "entity_type", "entity_id", "created_at"),
    )

    actor_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    event_type: Mapped[str] = mapped_column(String(200), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class AgentRun(UUIDMixin, TenantMixin, Base):
    """Provider-neutral, tenant-scoped record of one observable agent run."""

    __tablename__ = "agent_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_agent_runs_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_agent_runs_user_tenant",
        ),
        Index("ix_agent_runs_owner_created", "tenant_id", "user_id", "created_at"),
        Index("ix_agent_runs_task_status", "tenant_id", "task_type", "status"),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    conversation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    root_message_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    task_type: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="running", nullable=False)
    initial_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    final_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    initial_tier: Mapped[str | None] = mapped_column(String(32), nullable=True)
    final_tier: Mapped[str | None] = mapped_column(String(32), nullable=True)
    complexity_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    routing_decision: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE, default=dict, nullable=False
    )
    context_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE, default=dict, nullable=False
    )
    final_response: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    total_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_cached_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 8), default=Decimal("0"), nullable=False
    )
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    escalation_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    escalation_reasons: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    router_version: Mapped[str] = mapped_column(String(100), default="router-v1", nullable=False)
    training_eligible: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    training_exclusion_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    contains_pii: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    redaction_status: Mapped[str] = mapped_column(String(32), default="unredacted", nullable=False)
    consent_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    data_provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class AgentStep(UUIDMixin, TenantMixin, Base):
    """Observable trajectory step; never stores hidden chain-of-thought."""

    __tablename__ = "agent_steps"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_agent_steps_tenant_id_id"),
        UniqueConstraint("tenant_id", "run_id", "sequence", name="uq_agent_steps_sequence"),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["agent_runs.tenant_id", "agent_runs.id"],
            ondelete="CASCADE",
            name="fk_agent_steps_run_tenant",
        ),
        Index("ix_agent_steps_run_sequence", "tenant_id", "run_id", "sequence"),
    )

    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    input_state: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    output_state: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    tool_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    outcome_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    training_eligible: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    training_exclusion_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    contains_pii: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    redaction_status: Mapped[str] = mapped_column(String(32), default="unredacted", nullable=False)
    data_provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class ModelCall(UUIDMixin, TenantMixin, Base):
    """Normalized model-call accounting independent of provider response types."""

    __tablename__ = "model_calls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["agent_runs.tenant_id", "agent_runs.id"],
            ondelete="CASCADE",
            name="fk_model_calls_run_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "step_id"],
            ["agent_steps.tenant_id", "agent_steps.id"],
            ondelete="SET NULL",
            name="fk_model_calls_step_tenant",
        ),
        Index("ix_model_calls_run_created", "tenant_id", "run_id", "created_at"),
        Index("ix_model_calls_metrics", "tenant_id", "task_type", "provider", "model"),
    )

    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    step_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    model_tier: Mapped[str] = mapped_column(String(32), nullable=False)
    task_type: Mapped[str] = mapped_column(String(100), nullable=False)
    reasoning_effort: Mapped[str | None] = mapped_column(String(32), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 8), default=Decimal("0"), nullable=False
    )
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    escalation_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(300), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class EvalBudgetReservation(UUIDMixin, TenantMixin, Base):
    """One committed reservation for one paid evaluation model call."""

    __tablename__ = "evaluation_budget_reservations"
    __table_args__ = (
        CheckConstraint("reserved_cost_usd >= 0", name="ck_eval_budget_reserved_cost"),
        CheckConstraint(
            "settled_cost_usd IS NULL OR settled_cost_usd >= 0",
            name="ck_eval_budget_settled_cost",
        ),
        CheckConstraint("input_bytes >= 0", name="ck_eval_budget_input_bytes"),
        CheckConstraint(
            "max_output_tokens BETWEEN 0 AND 2048",
            name="ck_eval_budget_output_tokens",
        ),
        CheckConstraint(
            "status IN ('reserved', 'settled', 'uncertain')",
            name="ck_eval_budget_status",
        ),
        CheckConstraint(
            "uncertainty_reason IS NULL OR uncertainty_reason IN "
            "('provider_error', 'unknown_pricing', 'usage_unavailable')",
            name="ck_eval_budget_uncertainty_reason",
        ),
        Index(
            "ix_eval_budget_reservations_tenant_date",
            "tenant_id",
            "usage_date",
        ),
    )

    usage_date: Mapped[date] = mapped_column(Date, nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    reserved_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 8), nullable=False, default=Decimal("0")
    )
    settled_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 8), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="reserved")
    input_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    actual_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actual_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    actual_cached_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    uncertainty_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)


class UserFeedback(UUIDMixin, TenantMixin, Base):
    """Explicit or implicit feedback associated with an observable run."""

    __tablename__ = "user_feedback"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["agent_runs.tenant_id", "agent_runs.id"],
            ondelete="CASCADE",
            name="fk_user_feedback_run_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_user_feedback_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "step_id"],
            ["agent_steps.tenant_id", "agent_steps.id"],
            ondelete="SET NULL",
            name="fk_user_feedback_step_tenant",
        ),
        Index("ix_user_feedback_run_created", "tenant_id", "run_id", "created_at"),
    )

    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    step_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    feedback_type: Mapped[str] = mapped_column(String(64), nullable=False)
    dimension: Mapped[str | None] = mapped_column(String(100), nullable=True)
    sentiment: Mapped[str | None] = mapped_column(String(32), nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    training_eligible: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    training_exclusion_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    contains_pii: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    consent_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    data_provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class AgentEvaluation(UUIDMixin, TenantMixin, Base):
    """Redacted, tenant-scoped evaluation summary; raw traces stay in Git artifacts."""

    __tablename__ = "agent_evaluations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_agent_evaluations_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_agent_evaluations_creator_tenant",
        ),
        Index("ix_agent_evaluations_suite_created", "tenant_id", "suite_id", "created_at"),
        Index("ix_agent_evaluations_case_created", "tenant_id", "case_id", "created_at"),
    )

    created_by_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    suite_id: Mapped[str] = mapped_column(String(120), nullable=False)
    case_id: Mapped[str] = mapped_column(String(200), nullable=False)
    candidate_version: Mapped[str] = mapped_column(String(200), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(120), nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    hard_passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    quality_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 3), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost: Mapped[Decimal] = mapped_column(
        Numeric(12, 8), default=Decimal("0"), nullable=False
    )
    report_json: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class ImprovementCandidate(UUIDMixin, TenantMixin, Base):
    """Reviewable change proposal; approval never mutates source or production directly."""

    __tablename__ = "improvement_candidates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_improvement_candidates_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_improvement_candidates_creator_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "approved_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_improvement_candidates_approver_tenant",
        ),
        Index("ix_improvement_candidates_status", "tenant_id", "status", "created_at"),
    )

    created_by_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    case_id: Mapped[str] = mapped_column(String(200), nullable=False)
    candidate_type: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    patch_json: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    evaluation_json: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    approval_note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    approved_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)


class PlaceRecord(UUIDMixin, TenantMixin, Base):
    """Canonical VAYCA place identity, independent of any provider."""

    __tablename__ = "places"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_places_tenant_id_id"),
        Index("ix_places_tenant_category", "tenant_id", "primary_category"),
        Index("ix_places_tenant_normalized_name", "tenant_id", "normalized_name"),
    )

    canonical_name: Mapped[str] = mapped_column(String(300), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(300), nullable=False)
    latitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7), nullable=True)
    longitude: Mapped[Decimal | None] = mapped_column(Numeric(10, 7), nullable=True)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    city: Mapped[str | None] = mapped_column(String(200), nullable=True)
    region: Mapped[str | None] = mapped_column(String(200), nullable=True)
    country: Mapped[str | None] = mapped_column(String(100), nullable=True)
    primary_category: Mapped[str] = mapped_column(String(100), nullable=False)
    category_hierarchy: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    alternate_categories: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    website: Mapped[str | None] = mapped_column(String(2_000), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(100), nullable=True)
    operating_status: Mapped[str] = mapped_column(String(64), nullable=False, default="UNKNOWN")
    last_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PlaceExternalIdentity(UUIDMixin, TenantMixin, Base):
    """Provider identity attached to a canonical place, not the canonical place itself."""

    __tablename__ = "place_external_identities"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "provider", "provider_place_id", name="uq_place_external_identity"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="CASCADE",
            name="fk_place_external_identity_place_tenant",
        ),
        Index("ix_place_external_identity_place", "tenant_id", "place_id"),
    )

    place_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    provider_place_id: Mapped[str] = mapped_column(String(500), nullable=False)
    match_confidence: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class PlaceEvidenceRecord(UUIDMixin, TenantMixin, Base):
    """A time-bounded provider/editorial observation about a canonical place."""

    __tablename__ = "place_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="CASCADE",
            name="fk_place_evidence_place_tenant",
        ),
        Index("ix_place_evidence_place_signal", "tenant_id", "place_id", "signal_type"),
        Index("ix_place_evidence_expiry", "tenant_id", "expires_at"),
    )

    place_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_type: Mapped[str] = mapped_column(String(80), nullable=False)
    source_name: Mapped[str] = mapped_column(String(120), nullable=False)
    signal_type: Mapped[str] = mapped_column(String(80), nullable=False)
    value_json: Mapped[Any] = mapped_column("value", JSON_TYPE, nullable=True)
    normalized_value: Mapped[Decimal | None] = mapped_column(Numeric(8, 6), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reliability_weight: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class PlaceScoreRecord(UUIDMixin, TenantMixin, Base):
    """Versioned derived quality/confidence score for reproducible recommendation runs."""

    __tablename__ = "place_scores"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "place_id", "policy_id", "policy_version", name="uq_place_score_version"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="CASCADE",
            name="fk_place_score_place_tenant",
        ),
        Index("ix_place_scores_tier", "tenant_id", "tier"),
    )

    place_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    policy_id: Mapped[str] = mapped_column(String(80), nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    feature_version: Mapped[str] = mapped_column(String(80), nullable=False)
    tier: Mapped[str] = mapped_column(String(40), nullable=False)
    global_quality_score: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    recommendation_confidence: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    score_components: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE, default=dict, nullable=False
    )
    calculated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )


class PlaceFactRecord(UUIDMixin, TenantMixin, Base):
    """Structured, durable observation attached to a canonical place.

    The value is provider-neutral JSON.  Provenance and provider policy stay
    beside it so consumers can decide whether a value is usable without
    recovering a raw provider response.
    """

    __tablename__ = "place_facts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="CASCADE",
            name="fk_place_facts_place_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_user_id"],
            ["users.tenant_id", "users.id"],
            name="fk_place_facts_actor_user_tenant",
        ),
        Index(
            "ix_place_facts_place_type_observed",
            "tenant_id",
            "place_id",
            "fact_type",
            "observed_at",
        ),
        Index("ix_place_facts_freshness", "tenant_id", "freshness_expires_at"),
    )

    place_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    actor_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    fact_type: Mapped[str] = mapped_column(String(120), nullable=False)
    value_json: Mapped[Any] = mapped_column("value", JSON_TYPE, nullable=True)
    source: Mapped[str] = mapped_column(String(160), nullable=False)
    source_external_id: Mapped[str | None] = mapped_column(String(500), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    confidence: Mapped[Decimal] = mapped_column(
        Numeric(8, 6), default=Decimal("0.5"), nullable=False
    )
    freshness_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    provenance_json: Mapped[dict[str, Any]] = mapped_column(
        "provenance", JSON_TYPE, default=dict, nullable=False
    )
    evidence_json: Mapped[dict[str, Any]] = mapped_column(
        "evidence", JSON_TYPE, default=dict, nullable=False
    )
    provider_policy_json: Mapped[dict[str, Any]] = mapped_column(
        "provider_policy", JSON_TYPE, default=dict, nullable=False
    )
    durable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ephemeral: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class PlaceProviderBudgetRecord(UUIDMixin, TenantMixin, Base):
    """Durable per-user/day reservation totals for one paid place provider."""

    __tablename__ = "place_provider_budgets"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "user_id",
            "usage_date",
            "provider",
            name="uq_place_provider_budget_scope",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_place_provider_budget_user_tenant",
        ),
        CheckConstraint("reserved_calls >= 0", name="ck_place_provider_budget_calls"),
        CheckConstraint("reserved_cost_usd >= 0", name="ck_place_provider_budget_cost"),
        Index(
            "ix_place_provider_budget_user_date",
            "tenant_id",
            "user_id",
            "usage_date",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    usage_date: Mapped[date] = mapped_column(Date, nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    reserved_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reserved_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(12, 6), nullable=False, default=Decimal("0")
    )


class RecommendationRequestRecord(UUIDMixin, TenantMixin, Base):
    """Durable provenance for one recommendation request and its ranking config."""

    __tablename__ = "recommendation_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_recommendation_requests_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_recommendation_requests_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_recommendation_requests_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "agent_run_id"],
            ["agent_runs.tenant_id", "agent_runs.id"],
            ondelete="CASCADE",
            name="fk_recommendation_requests_run_tenant",
        ),
        Index("ix_recommendation_requests_owner_created", "tenant_id", "user_id", "created_at"),
        Index("ix_recommendation_requests_trip_created", "tenant_id", "trip_id", "created_at"),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    agent_run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    query: Mapped[str] = mapped_column(Text, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    pack_id: Mapped[str] = mapped_column(String(100), nullable=False)
    pack_version: Mapped[int] = mapped_column(Integer, nullable=False)
    ranking_strategy: Mapped[str] = mapped_column(String(100), nullable=False)
    ranking_version: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    retrieved_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    filtered_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    filter_reasons: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    context_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON_TYPE, default=dict, nullable=False
    )
    taste_evidence_keys: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    data_provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class RecommendationCandidateRecord(UUIDMixin, TenantMixin, Base):
    """Immutable normalized candidate snapshot used by one recommendation request."""

    __tablename__ = "recommendation_candidates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_recommendation_candidates_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "recommendation_request_id"],
            ["recommendation_requests.tenant_id", "recommendation_requests.id"],
            ondelete="CASCADE",
            name="fk_recommendation_candidates_request_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "canonical_place_id"],
            ["places.tenant_id", "places.id"],
            ondelete="SET NULL",
            name="fk_recommendation_candidates_place_tenant",
        ),
        Index(
            "ix_recommendation_candidates_request_position",
            "tenant_id",
            "recommendation_request_id",
            "retrieval_position",
        ),
    )

    recommendation_request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    canonical_place_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    provider_id: Mapped[str | None] = mapped_column(String(500), nullable=True)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    retrieval_position: Mapped[int] = mapped_column(Integer, nullable=False)
    passed_filters: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    filter_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)
    rank_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score: Mapped[Decimal | None] = mapped_column(Numeric(8, 6), nullable=True)
    place_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    data_provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class RecommendationFeatureRecord(UUIDMixin, TenantMixin, Base):
    """One explainable feature contribution for one candidate."""

    __tablename__ = "recommendation_features"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "candidate_id",
            "feature_name",
            name="uq_recommendation_features_candidate_name",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "candidate_id"],
            ["recommendation_candidates.tenant_id", "recommendation_candidates.id"],
            ondelete="CASCADE",
            name="fk_recommendation_features_candidate_tenant",
        ),
        Index("ix_recommendation_features_candidate", "tenant_id", "candidate_id"),
    )

    candidate_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    feature_name: Mapped[str] = mapped_column(String(100), nullable=False)
    raw_value: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    normalized_value: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    weight: Mapped[Decimal] = mapped_column(Numeric(8, 6), nullable=False)
    contribution: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")


class RecommendationEventRecord(UUIDMixin, TenantMixin, Base):
    """Durable lifecycle/feedback event without storing hidden model reasoning."""

    __tablename__ = "recommendation_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_recommendation_events_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "recommendation_request_id"],
            ["recommendation_requests.tenant_id", "recommendation_requests.id"],
            ondelete="CASCADE",
            name="fk_recommendation_events_request_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "candidate_id"],
            ["recommendation_candidates.tenant_id", "recommendation_candidates.id"],
            ondelete="CASCADE",
            name="fk_recommendation_events_candidate_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_recommendation_events_user_tenant",
        ),
        Index(
            "ix_recommendation_events_request_created",
            "tenant_id",
            "recommendation_request_id",
            "created_at",
        ),
    )

    recommendation_request_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    candidate_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    data_provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)


class AgentFailure(UUIDMixin, TenantMixin, Base):
    """One redacted, tenant-scoped failure occurrence at an agent boundary."""

    __tablename__ = "agent_failures"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_agent_failures_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL",
            name="fk_agent_failures_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="SET NULL",
            name="fk_agent_failures_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "agent_run_id"],
            ["agent_runs.tenant_id", "agent_runs.id"],
            ondelete="SET NULL",
            name="fk_agent_failures_run_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "recommendation_request_id"],
            ["recommendation_requests.tenant_id", "recommendation_requests.id"],
            ondelete="SET NULL",
            name="fk_agent_failures_recommendation_request_tenant",
        ),
        CheckConstraint(
            "occurrence_status IN ('observed','terminal')",
            name="ck_agent_failures_occurrence_status",
        ),
        CheckConstraint(
            "github_sync_status IN ('pending','processing','synced','failed')",
            name="ck_agent_failures_github_sync_status",
        ),
        Index("ix_agent_failures_tenant_created", "tenant_id", "created_at", "id"),
        Index("ix_agent_failures_fingerprint_created", "fingerprint", "created_at", "id"),
        Index("ix_agent_failures_github_sync", "github_sync_status", "created_at", "id"),
    )

    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    code: Mapped[str] = mapped_column(String(100), nullable=False)
    stage: Mapped[str] = mapped_column(String(80), nullable=False)
    operation: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    retryable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider_request_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    safe_context: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    occurrence_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="observed", server_default=text("'observed'")
    )
    request_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    agent_run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    recommendation_request_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), nullable=True
    )
    trip_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    correlation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    causation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    redaction_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="redacted", server_default=text("'redacted'")
    )
    consent_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    raw_trace_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    lab_case_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    github_sync_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default=text("'pending'")
    )
    github_issue_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_issue_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    github_sync_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    github_sync_error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    github_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MonitoringSubscription(UUIDMixin, TenantMixin, Base):
    __tablename__ = "monitoring_subscriptions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "provider", "subject", name="uq_monitoring_subscriptions_subject"
        ),
        UniqueConstraint("tenant_id", "id", name="uq_monitoring_subscriptions_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_monitoring_subscriptions_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_monitoring_subscriptions_user_tenant",
        ),
        CheckConstraint(
            "interval_seconds > 0",
            name="ck_monitoring_subscriptions_interval",
        ),
        Index("ix_monitoring_subscriptions_due", "tenant_id", "status", "next_check_at"),
    )

    trip_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=900)
    next_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_state_fingerprint: Mapped[str | None] = mapped_column(String(300), nullable=True)
    last_state_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON_TYPE, nullable=True)
    last_state_observed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_state_sequence: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    monitor_claim_token: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    monitor_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class MonitoringObservation(UUIDMixin, TenantMixin, Base):
    __tablename__ = "monitoring_observations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "subscription_id"],
            ["monitoring_subscriptions.tenant_id", "monitoring_subscriptions.id"],
            ondelete="CASCADE",
            name="fk_monitoring_observations_subscription_tenant",
        ),
        Index(
            "ix_monitoring_observations_subscription_time",
            "tenant_id",
            "subscription_id",
            "observed_at",
        ),
    )

    subscription_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    fingerprint: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    source: Mapped[str] = mapped_column(String(100), nullable=False)


class GraphEntityType(UUIDMixin, TenantMixin, Base):
    """Tenant-scoped registry entry for a graph-addressable entity type."""

    __tablename__ = "graph_entity_types"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_graph_entity_types_tenant_id_id"),
        UniqueConstraint("tenant_id", "key", name="uq_graph_entity_types_key"),
        Index("ix_graph_entity_types_active", "tenant_id", "active"),
    )

    key: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    property_schema: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(50), default="v1", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class GraphEntity(UUIDMixin, TenantMixin, Base):
    """Stable graph identity that points at a canonical domain record."""

    __tablename__ = "graph_entities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_graph_entities_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "entity_type_id",
            "canonical_ref",
            name="uq_graph_entities_canonical_ref",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "entity_type_id"],
            ["graph_entity_types.tenant_id", "graph_entity_types.id"],
            ondelete="RESTRICT",
            name="fk_graph_entities_type_tenant",
        ),
        Index("ix_graph_entities_type", "tenant_id", "entity_type_id"),
    )

    entity_type_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    canonical_ref: Mapped[str] = mapped_column(String(300), nullable=False)
    display_name: Mapped[str] = mapped_column(String(300), nullable=False)
    properties_json: Mapped[dict[str, Any]] = mapped_column(
        "properties", JSON_TYPE, default=dict, nullable=False
    )
    schema_version: Mapped[str] = mapped_column(String(50), default="v1", nullable=False)


class GraphRelationshipType(UUIDMixin, TenantMixin, Base):
    """Registry entry for directed or symmetric graph relationships."""

    __tablename__ = "graph_relationship_types"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_graph_relationship_types_tenant_id_id"),
        UniqueConstraint("tenant_id", "key", name="uq_graph_relationship_types_key"),
        Index("ix_graph_relationship_types_active", "tenant_id", "active"),
    )

    key: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    directionality: Mapped[str] = mapped_column(String(32), default="directed", nullable=False)
    supports_dimension: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    supports_strength: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    supports_confidence: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allowed_source_types: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    allowed_target_types: Mapped[list[str]] = mapped_column(JSON_TYPE, default=list, nullable=False)
    property_schema: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(50), default="v1", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class GraphDimension(UUIDMixin, TenantMixin, Base):
    """Extensible category/taste dimension; new vocabulary needs no schema change."""

    __tablename__ = "graph_dimensions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_graph_dimensions_tenant_id_id"),
        UniqueConstraint("tenant_id", "key", name="uq_graph_dimensions_key"),
        ForeignKeyConstraint(
            ["tenant_id", "parent_dimension_id"],
            ["graph_dimensions.tenant_id", "graph_dimensions.id"],
            ondelete="SET NULL",
            name="fk_graph_dimensions_parent_tenant",
        ),
        Index("ix_graph_dimensions_active", "tenant_id", "active"),
    )

    key: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    parent_dimension_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    description: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    property_schema: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(50), default="v1", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class GraphRelationship(UUIDMixin, TenantMixin, Base):
    """A provenance-bearing edge between graph entities."""

    __tablename__ = "graph_relationships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "dedupe_key", name="uq_graph_relationships_dedupe"),
        ForeignKeyConstraint(
            ["tenant_id", "source_entity_id"],
            ["graph_entities.tenant_id", "graph_entities.id"],
            ondelete="CASCADE",
            name="fk_graph_relationships_source_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "target_entity_id"],
            ["graph_entities.tenant_id", "graph_entities.id"],
            ondelete="CASCADE",
            name="fk_graph_relationships_target_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "relationship_type_id"],
            ["graph_relationship_types.tenant_id", "graph_relationship_types.id"],
            ondelete="RESTRICT",
            name="fk_graph_relationships_type_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dimension_id"],
            ["graph_dimensions.tenant_id", "graph_dimensions.id"],
            ondelete="SET NULL",
            name="fk_graph_relationships_dimension_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "context_entity_id"],
            ["graph_entities.tenant_id", "graph_entities.id"],
            ondelete="SET NULL",
            name="fk_graph_relationships_context_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL",
            name="fk_graph_relationships_creator_tenant",
        ),
        Index("ix_graph_relationships_source", "tenant_id", "source_entity_id", "status"),
        Index("ix_graph_relationships_target", "tenant_id", "target_entity_id", "status"),
        Index(
            "ix_graph_relationships_lookup",
            "tenant_id",
            "relationship_type_id",
            "dimension_id",
            "context_entity_id",
        ),
    )

    source_entity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    target_entity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    relationship_type_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    dimension_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    context_entity_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    strength: Mapped[Decimal | None] = mapped_column(Numeric(6, 5), nullable=True)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(6, 5), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    properties_json: Mapped[dict[str, Any]] = mapped_column(
        "properties", JSON_TYPE, default=dict, nullable=False
    )
    provenance_json: Mapped[dict[str, Any]] = mapped_column(
        "provenance", JSON_TYPE, default=dict, nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)


class Person(UUIDMixin, TenantMixin, Base):
    """Social identity that may exist before or without a VAYCA account."""

    __tablename__ = "people"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_people_tenant_id_id"),
        UniqueConstraint("tenant_id", "graph_entity_id", name="uq_people_graph_entity"),
        ForeignKeyConstraint(
            ["tenant_id", "graph_entity_id"],
            ["graph_entities.tenant_id", "graph_entities.id"],
            ondelete="RESTRICT",
            name="fk_people_graph_entity_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "linked_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL",
            name="fk_people_linked_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL",
            name="fk_people_creator_tenant",
        ),
    )

    graph_entity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    linked_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    created_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON_TYPE, default=dict, nullable=False
    )


class UserPersonLink(UUIDMixin, TenantMixin, Base):
    """Verified or explicitly created link between an account and a person."""

    __tablename__ = "user_person_links"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "person_id", name="uq_user_person_links"),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_user_person_links_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="CASCADE",
            name="fk_user_person_links_person_tenant",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    person_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    link_type: Mapped[str] = mapped_column(String(32), default="account", nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TripPerson(UUIDMixin, TenantMixin, Base):
    """Trip participation for a person who may not have an account."""

    __tablename__ = "trip_people"
    __table_args__ = (
        UniqueConstraint("tenant_id", "trip_id", "person_id", name="uq_trip_people"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_people_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="CASCADE",
            name="fk_trip_people_person_tenant",
        ),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    person_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="traveler", nullable=False)
    source: Mapped[str] = mapped_column(String(64), default="manual", nullable=False)


class ContextMembership(UUIDMixin, TenantMixin, Base):
    """Explicit context participation for a person in a shared space."""

    __tablename__ = "context_memberships"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "space_id", "person_id", name="uq_context_memberships_space_person"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "space_id"],
            ["shared_spaces.tenant_id", "shared_spaces.id"],
            ondelete="CASCADE",
            name="fk_context_memberships_space_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="CASCADE",
            name="fk_context_memberships_person_tenant",
        ),
        CheckConstraint("role IN ('owner','member','viewer')", name="ck_context_memberships_role"),
        CheckConstraint(
            "status IN ('invited','active','removed')", name="ck_context_memberships_status"
        ),
        Index("ix_context_memberships_space_status", "tenant_id", "space_id", "status"),
    )

    space_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    person_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="member")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")


class ContextFactRecord(UUIDMixin, TenantMixin, Base):
    """Persisted typed context fact with explicit provenance and visibility."""

    __tablename__ = "context_facts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_context_facts_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "owner_person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="CASCADE",
            name="fk_context_facts_owner_person_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_id"],
            ["people.tenant_id", "people.id"],
            ondelete="CASCADE",
            name="fk_context_facts_subject_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "space_id"],
            ["shared_spaces.tenant_id", "shared_spaces.id"],
            ondelete="CASCADE",
            name="fk_context_facts_space_tenant",
        ),
        CheckConstraint("strength IN ('hard','strong','weak')", name="ck_context_facts_strength"),
        CheckConstraint(
            "visibility IN ('private','space','explicit','derived')",
            name="ck_context_facts_visibility",
        ),
        Index("ix_context_facts_space_kind", "tenant_id", "space_id", "kind"),
        Index("ix_context_facts_owner", "tenant_id", "owner_person_id", "kind"),
    )

    owner_person_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    subject_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    value_json: Mapped[dict[str, Any]] = mapped_column("value", JSON_TYPE, nullable=False)
    strength: Mapped[str] = mapped_column(String(16), nullable=False, default="weak")
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(6, 5), nullable=True)
    space_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="private")
    provenance_json: Mapped[dict[str, Any]] = mapped_column(
        "provenance", JSON_TYPE, nullable=False, default=dict
    )


class ContextGrantRecord(UUIDMixin, TenantMixin, Base):
    """Per-fact, per-space permission for use and disclosure."""

    __tablename__ = "context_grants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "fact_id", "space_id", name="uq_context_grants_fact_space"),
        ForeignKeyConstraint(
            ["tenant_id", "fact_id"],
            ["context_facts.tenant_id", "context_facts.id"],
            ondelete="CASCADE",
            name="fk_context_grants_fact_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "space_id"],
            ["shared_spaces.tenant_id", "shared_spaces.id"],
            ondelete="CASCADE",
            name="fk_context_grants_space_tenant",
        ),
        Index("ix_context_grants_space_active", "tenant_id", "space_id", "active"),
    )

    fact_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    space_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    allow_use: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    allow_disclosure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class ShareGrant(UUIDMixin, TenantMixin, Base):
    """Opaque, scoped capability used to start a trip-share claim flow."""

    __tablename__ = "share_grants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_share_grants_tenant_id_id"),
        UniqueConstraint("tenant_id", "token_hash", name="uq_share_grants_token_hash"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_share_grants_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "creator_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_share_grants_creator_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "intended_person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="SET NULL",
            name="fk_share_grants_person_tenant",
        ),
        Index("ix_share_grants_trip_status", "tenant_id", "trip_id", "revoked_at", "expires_at"),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    creator_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    permission_set: Mapped[dict[str, bool]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    preview_json: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    intended_person_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    recipient_binding: Mapped[str | None] = mapped_column(String(128), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    max_claims: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    claims_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)


class Invitation(UUIDMixin, TenantMixin, Base):
    """Recipient-facing lifecycle kept separate from the share capability."""

    __tablename__ = "invitations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "share_grant_id"],
            ["share_grants.tenant_id", "share_grants.id"],
            ondelete="CASCADE",
            name="fk_invitations_grant_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "inviter_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_invitations_inviter_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="SET NULL",
            name="fk_invitations_person_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claimed_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL",
            name="fk_invitations_claimed_user_tenant",
        ),
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_invitations_delivery_idempotency",
        ),
        Index("ix_invitations_status", "tenant_id", "status", "created_at"),
    )

    share_grant_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    inviter_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    person_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient_binding: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claimed_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(300), nullable=True)


class TripAccess(UUIDMixin, TenantMixin, Base):
    """Persistent post-claim access; owner access remains canonical on trips."""

    __tablename__ = "trip_access"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_trip_access_tenant_id_id"),
        UniqueConstraint("tenant_id", "trip_id", "user_id", name="uq_trip_access_user"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_access_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_trip_access_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_share_grant_id"],
            ["share_grants.tenant_id", "share_grants.id"],
            ondelete="SET NULL",
            name="fk_trip_access_grant_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "granted_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL",
            name="fk_trip_access_granter_tenant",
        ),
        Index("ix_trip_access_lookup", "tenant_id", "trip_id", "revoked_at"),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_share_grant_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    permission_set: Mapped[dict[str, bool]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    granted_by_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TripAccessSession(UUIDMixin, TenantMixin, Base):
    """Revocable browser capability backed by current TripAccess permissions."""

    __tablename__ = "trip_access_sessions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "token_hash", name="uq_trip_access_sessions_token_hash"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_access_sessions_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_trip_access_sessions_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "access_id"],
            ["trip_access.tenant_id", "trip_access.id"],
            ondelete="CASCADE",
            name="fk_trip_access_sessions_access_tenant",
        ),
        Index("ix_trip_access_sessions_lookup", "tenant_id", "trip_id", "user_id", "revoked_at"),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    access_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    access_mode: Mapped[str] = mapped_column(String(16), default="view", nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TripLineage(UUIDMixin, TenantMixin, Base):
    """Immutable parent/child relationship for copied itineraries."""

    __tablename__ = "trip_lineage"
    __table_args__ = (
        UniqueConstraint("tenant_id", "child_trip_id", name="uq_trip_lineage_child"),
        ForeignKeyConstraint(
            ["tenant_id", "parent_trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="RESTRICT",
            name="fk_trip_lineage_parent_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "child_trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_lineage_child_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "copied_by_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="RESTRICT",
            name="fk_trip_lineage_copier_tenant",
        ),
    )

    parent_trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    child_trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    copied_by_user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)


class TripSave(UUIDMixin, TenantMixin, Base):
    """A bookmark of another trip that does not mutate its source."""

    __tablename__ = "trip_saves"
    __table_args__ = (
        UniqueConstraint("tenant_id", "trip_id", "user_id", name="uq_trip_saves_user"),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="CASCADE",
            name="fk_trip_saves_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_trip_saves_user_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_share_grant_id"],
            ["share_grants.tenant_id", "share_grants.id"],
            ondelete="SET NULL",
            name="fk_trip_saves_grant_tenant",
        ),
    )

    trip_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_share_grant_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)


class FriendRequest(UUIDMixin, TenantMixin, Base):
    """Explicit friendship workflow; sharing or claiming never creates this row."""

    __tablename__ = "friend_requests"
    __table_args__ = (
        CheckConstraint(
            "sender_person_id <> recipient_person_id", name="ck_friend_request_not_self"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "sender_person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="CASCADE",
            name="fk_friend_requests_sender_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "recipient_person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="CASCADE",
            name="fk_friend_requests_recipient_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_share_grant_id"],
            ["share_grants.tenant_id", "share_grants.id"],
            ondelete="SET NULL",
            name="fk_friend_requests_grant_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="SET NULL",
            name="fk_friend_requests_trip_tenant",
        ),
        Index("ix_friend_requests_recipient_status", "tenant_id", "recipient_person_id", "status"),
    )

    sender_person_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    recipient_person_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_share_grant_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    source_trip_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SignalType(UUIDMixin, TenantMixin, Base):
    """Extensible registry for behavioral and outcome signals."""

    __tablename__ = "signal_types"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_signal_types_tenant_id_id"),
        UniqueConstraint("tenant_id", "key", name="uq_signal_types_key"),
    )

    key: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), default="", nullable=False)
    schema_version: Mapped[str] = mapped_column(String(50), default="v1", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Signal(UUIDMixin, TenantMixin, Base):
    """Structured behavior with actor, target, context, and provenance."""

    __tablename__ = "signals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_signals_idempotency"),
        ForeignKeyConstraint(
            ["tenant_id", "actor_entity_id"],
            ["graph_entities.tenant_id", "graph_entities.id"],
            ondelete="CASCADE",
            name="fk_signals_actor_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "signal_type_id"],
            ["signal_types.tenant_id", "signal_types.id"],
            ondelete="RESTRICT",
            name="fk_signals_type_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "target_entity_id"],
            ["graph_entities.tenant_id", "graph_entities.id"],
            ondelete="CASCADE",
            name="fk_signals_target_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "trip_id"],
            ["trips.tenant_id", "trips.id"],
            ondelete="SET NULL",
            name="fk_signals_trip_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "context_entity_id"],
            ["graph_entities.tenant_id", "graph_entities.id"],
            ondelete="SET NULL",
            name="fk_signals_context_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dimension_id"],
            ["graph_dimensions.tenant_id", "graph_dimensions.id"],
            ondelete="SET NULL",
            name="fk_signals_dimension_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_person_id"],
            ["people.tenant_id", "people.id"],
            ondelete="SET NULL",
            name="fk_signals_source_person_tenant",
        ),
        Index("ix_signals_actor_time", "tenant_id", "actor_entity_id", "observed_at"),
        Index("ix_signals_target_time", "tenant_id", "target_entity_id", "observed_at"),
    )

    actor_entity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    signal_type_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    target_entity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    trip_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    context_entity_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    dimension_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    value_numeric: Mapped[Decimal | None] = mapped_column(Numeric(6, 5), nullable=True)
    explicit_or_inferred: Mapped[str] = mapped_column(
        String(32), default="explicit", nullable=False
    )
    source_person_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    provenance_json: Mapped[dict[str, Any]] = mapped_column(
        "provenance", JSON_TYPE, default=dict, nullable=False
    )
    properties_json: Mapped[dict[str, Any]] = mapped_column(
        "properties", JSON_TYPE, default=dict, nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, server_default=func.now(), nullable=False
    )


class DomainEvent(UUIDMixin, TenantMixin, Base):
    """Small durable event record for idempotent domain integrations."""

    __tablename__ = "domain_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_domain_events_idempotency"),
        ForeignKeyConstraint(
            ["tenant_id", "actor_user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="SET NULL",
            name="fk_domain_events_actor_tenant",
        ),
        Index("ix_domain_events_aggregate", "tenant_id", "aggregate_type", "aggregate_id"),
        Index("ix_domain_events_processing", "tenant_id", "processing_status", "created_at"),
    )

    event_type: Mapped[str] = mapped_column(String(200), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(100), nullable=False)
    aggregate_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    actor_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_TYPE, default=dict, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(50), default="v1", nullable=False)
    correlation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    causation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    processing_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ``metadata`` is reserved on SQLAlchemy's declarative base, while it remains
# the public JSON field name on the domain contracts.  Keep the SQL column name
# and expose a narrow instance alias after declarative mapping has completed.
def _metadata_value(self: Any) -> dict[str, Any]:
    return self.metadata_json


def _set_metadata_value(self: Any, value: Mapping[str, Any]) -> None:
    self.metadata_json = dict(value)


for _model in (
    Tenant,
    ChannelIdentity,
    Conversation,
    ConversationParticipant,
    Message,
    Person,
    TripTraveler,
    TripItem,
    TripItemTraveler,
    MonitoringSubscription,
):
    setattr(_model, "metadata", property(_metadata_value, _set_metadata_value))


__all__ = [
    "AgentFailure",
    "Approval",
    "AgentEvaluation",
    "AuditLog",
    "Base",
    "ChannelIdentity",
    "Conversation",
    "ConversationParticipant",
    "ContextFactRecord",
    "ContextGrantRecord",
    "ContextMembership",
    "DomainEvent",
    "ExecutionRecord",
    "ExternalEvent",
    "FriendRequest",
    "GraphDimension",
    "GraphEntity",
    "GraphEntityType",
    "GraphRelationship",
    "GraphRelationshipType",
    "Invitation",
    "ImprovementCandidate",
    "JSON_TYPE",
    "Message",
    "MonitoringObservation",
    "MonitoringSubscription",
    "PlaceEvidenceRecord",
    "PlaceExternalIdentity",
    "PlaceFactRecord",
    "PlaceRecord",
    "PlaceScoreRecord",
    "Person",
    "Preference",
    "ProposedAction",
    "RecommendationCandidateRecord",
    "RecommendationEventRecord",
    "RecommendationFeatureRecord",
    "RecommendationRequestRecord",
    "ShareGrant",
    "SharedSpace",
    "Signal",
    "SignalType",
    "Tenant",
    "TravelPolicy",
    "Trip",
    "TripAccess",
    "TripAccessSession",
    "TripDependency",
    "TripItem",
    "TripItemTraveler",
    "TripLineage",
    "TripMember",
    "TripPerson",
    "TripSave",
    "TripTraveler",
    "UserPersonLink",
    "User",
    "VisionBoard",
    "VisionBoardItem",
    "WebhookEvent",
]
