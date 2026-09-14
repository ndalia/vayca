"""Tenant-scoped repositories used by the API and deterministic graph."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from vayca_agent.domain.actions import AuditLog as AuditLogContract
from vayca_agent.domain.actions import ExecutionRecord as ExecutionContract
from vayca_agent.domain.actions import ProposedAction as ProposedActionContract
from vayca_agent.domain.approvals import Approval as ApprovalContract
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
from vayca_agent.domain.events import ExternalEvent as ExternalEventContract
from vayca_agent.domain.identity import Trip as TripContract
from vayca_agent.domain.identity import User as UserContract
from vayca_agent.domain.trips import TripDependency as TripDependencyContract
from vayca_agent.domain.trips import TripItem as TripItemContract

from .models import (
    Approval,
    AuditLog,
    ChannelIdentity,
    ContextMembership,
    Conversation,
    ConversationParticipant,
    ExecutionRecord,
    ExternalEvent,
    Message,
    MonitoringObservation,
    MonitoringSubscription,
    OutboundDelivery,
    Preference,
    ProposedAction,
    SharedSpace,
    Tenant,
    TravelPolicy,
    Trip,
    TripDependency,
    TripItem,
    TripItemTraveler,
    TripMember,
    TripTraveler,
    User,
    VisionBoard,
    VisionBoardItem,
    WebhookEvent,
)
from .session import UnitOfWork


class RepositoryError(RuntimeError):
    """Base exception for repository-level invariants."""


class NotFoundError(RepositoryError):
    """Raised when a tenant-scoped record is absent."""


class TenantScopeError(RepositoryError):
    """Raised when a record's tenant does not match the request scope."""


class ApprovalAlreadyResolvedError(RepositoryError):
    """Raised when an approval response races with or follows another response."""


def _utc(value: datetime | None, field: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return value.astimezone(UTC)


class Repository:
    """Small cohesive repository for canonical application records.

    Every private operation takes ``tenant_id`` explicitly.  The database also
    carries tenant-aware composite foreign keys so a caller cannot join a row
    from another tenant by supplying a mismatched child id.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _get(self, model: Any, tenant_id: UUID, record_id: UUID) -> Any | None:
        result = await self.session.execute(
            select(model).where(model.id == record_id, model.tenant_id == tenant_id)
        )
        return result.scalar_one_or_none()

    async def _required(self, model: Any, tenant_id: UUID, record_id: UUID) -> Any:
        row = await self._get(model, tenant_id, record_id)
        if row is None:
            raise NotFoundError(f"{model.__tablename__} record {record_id} is not in tenant scope")
        return row

    async def _insert_idempotent(
        self,
        model: Any,
        values: Mapping[str, Any],
        conflict_columns: Sequence[str],
    ) -> tuple[Any, bool]:
        """Insert once and return ``(row, inserted)`` under concurrent retries."""

        bind = self.session.get_bind()
        dialect = bind.dialect.name
        insert = postgres_insert if dialect == "postgresql" else sqlite_insert
        statement = (
            insert(model)
            .values(dict(values))
            .on_conflict_do_nothing(index_elements=list(conflict_columns))
            .returning(model)
        )
        result = await self.session.execute(statement)
        row = result.scalar_one_or_none()
        if row is not None:
            return row, True
        result = await self.session.execute(
            select(model).where(
                *[getattr(model, column) == values[column] for column in conflict_columns]
            )
        )
        row = result.scalar_one_or_none()
        if row is None:
            raise RepositoryError(f"idempotent insert for {model.__tablename__} returned no row")
        return row, False

    async def create_tenant(
        self,
        slug: str,
        name: str,
        *,
        tenant_id: UUID | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> Tenant:
        row = Tenant(
            id=tenant_id or uuid4(),
            slug=slug,
            name=name,
            metadata_json=dict(metadata or {}),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_tenant(self, tenant_id: UUID) -> Tenant | None:
        return await self.session.get(Tenant, tenant_id)

    async def create_user(
        self,
        tenant_id: UUID,
        *,
        display_name: str,
        timezone: str = "UTC",
        home_airport: str | None = None,
        user_id: UUID | None = None,
    ) -> User:
        row = User(
            id=user_id or uuid4(),
            tenant_id=tenant_id,
            display_name=display_name,
            timezone=timezone,
            home_airport=home_airport,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_user(self, tenant_id: UUID, user_id: UUID) -> User | None:
        return await self._get(User, tenant_id, user_id)

    async def get_or_create_user(
        self,
        tenant_id: UUID,
        *,
        user_id: UUID,
        display_name: str,
        timezone: str = "UTC",
        home_airport: str | None = None,
    ) -> tuple[User, bool]:
        """Create a stable tenant-scoped user for an external identity."""

        return await self._insert_idempotent(
            User,
            {
                "id": user_id,
                "tenant_id": tenant_id,
                "display_name": display_name,
                "timezone": timezone,
                "home_airport": home_airport,
            },
            ("tenant_id", "id"),
        )

    async def create_channel_identity(
        self,
        tenant_id: UUID,
        *,
        provider: str,
        channel: Channel,
        external_identity: str,
        user_id: UUID | None = None,
        display_name: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        identity_id: UUID | None = None,
    ) -> ChannelIdentity:
        row = ChannelIdentity(
            id=identity_id or uuid4(),
            tenant_id=tenant_id,
            provider=provider,
            channel=channel,
            external_identity=external_identity,
            user_id=user_id,
            display_name=display_name,
            metadata_json=dict(metadata or {}),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_channel_identity(
        self,
        tenant_id: UUID,
        identity_id: UUID,
    ) -> ChannelIdentity | None:
        return await self._get(ChannelIdentity, tenant_id, identity_id)

    async def find_channel_identity(
        self,
        tenant_id: UUID,
        *,
        provider: str,
        channel: Channel,
        external_identity: str,
    ) -> ChannelIdentity | None:
        result = await self.session.execute(
            select(ChannelIdentity).where(
                ChannelIdentity.tenant_id == tenant_id,
                ChannelIdentity.provider == provider,
                ChannelIdentity.channel == channel,
                ChannelIdentity.external_identity == external_identity,
            )
        )
        return result.scalar_one_or_none()

    async def find_channel_identity_for_user(
        self,
        tenant_id: UUID,
        *,
        provider: str,
        channel: Channel,
        user_id: UUID,
    ) -> ChannelIdentity | None:
        result = await self.session.execute(
            select(ChannelIdentity).where(
                ChannelIdentity.tenant_id == tenant_id,
                ChannelIdentity.provider == provider,
                ChannelIdentity.channel == channel,
                ChannelIdentity.user_id == user_id,
            )
        )
        return result.scalars().first()

    async def get_or_create_channel_identity(
        self,
        tenant_id: UUID,
        *,
        provider: str,
        channel: Channel,
        external_identity: str,
        user_id: UUID | None = None,
        display_name: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        identity_id: UUID | None = None,
    ) -> tuple[ChannelIdentity, bool]:
        return await self._insert_idempotent(
            ChannelIdentity,
            {
                "id": identity_id or uuid4(),
                "tenant_id": tenant_id,
                "provider": provider,
                "channel": channel,
                "external_identity": external_identity,
                "user_id": user_id,
                "display_name": display_name,
                "metadata_json": dict(metadata or {}),
            },
            ("tenant_id", "provider", "channel", "external_identity"),
        )

    async def create_conversation(
        self,
        tenant_id: UUID,
        *,
        owner_user_id: UUID | None = None,
        channel_identity_id: UUID | None = None,
        provider: str = "internal",
        channel: Channel = Channel.TEST,
        external_thread_id: str | None = None,
        subject: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        conversation_id: UUID | None = None,
    ) -> Conversation:
        row = Conversation(
            id=conversation_id or uuid4(),
            tenant_id=tenant_id,
            owner_user_id=owner_user_id,
            channel_identity_id=channel_identity_id,
            provider=provider,
            channel=channel,
            external_thread_id=external_thread_id,
            subject=subject,
            metadata_json=dict(metadata or {}),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_conversation(
        self,
        tenant_id: UUID,
        conversation_id: UUID,
    ) -> Conversation | None:
        return await self._get(Conversation, tenant_id, conversation_id)

    async def find_conversation_by_thread(
        self,
        tenant_id: UUID,
        *,
        owner_user_id: UUID,
        provider: str,
        channel: Channel,
        external_thread_id: str,
    ) -> Conversation | None:
        result = await self.session.execute(
            select(Conversation).where(
                Conversation.tenant_id == tenant_id,
                Conversation.owner_user_id == owner_user_id,
                Conversation.provider == provider,
                Conversation.channel == channel,
                Conversation.external_thread_id == external_thread_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_conversations(
        self,
        tenant_id: UUID,
        *,
        owner_user_id: UUID,
        provider: str | None = None,
        channel: Channel | None = None,
        limit: int = 20,
    ) -> list[Conversation]:
        statement = select(Conversation).where(
            Conversation.tenant_id == tenant_id,
            Conversation.owner_user_id == owner_user_id,
        )
        if provider is not None:
            statement = statement.where(Conversation.provider == provider)
        if channel is not None:
            statement = statement.where(Conversation.channel == channel)
        result = await self.session.execute(
            statement.order_by(
                Conversation.updated_at.desc(), Conversation.created_at.desc()
            ).limit(max(1, min(limit, 100)))
        )
        return list(result.scalars())

    async def find_conversation_by_reply(
        self,
        tenant_id: UUID,
        *,
        owner_user_id: UUID,
        provider: str,
        channel: Channel,
        reply_to_id: str,
    ) -> Conversation | None:
        delivery = await self.session.scalar(
            select(OutboundDelivery).where(
                OutboundDelivery.tenant_id == tenant_id,
                OutboundDelivery.user_id == owner_user_id,
                OutboundDelivery.external_message_id == reply_to_id,
            )
        )
        thread_id = (delivery.message or {}).get("thread_id") if delivery else None
        if not isinstance(thread_id, str) or not thread_id.strip():
            return None
        return await self.find_conversation_by_thread(
            tenant_id,
            owner_user_id=owner_user_id,
            provider=provider,
            channel=channel,
            external_thread_id=thread_id,
        )

    async def find_conversation_for_message(
        self,
        tenant_id: UUID,
        *,
        owner_user_id: UUID,
        provider: str,
        channel: Channel,
        conversation_id: UUID | None = None,
        external_thread_id: str | None = None,
        reply_to_id: str | None = None,
    ) -> Conversation | None:
        if conversation_id is not None:
            conversation = await self.get_conversation(tenant_id, conversation_id)
            if (
                conversation is not None
                and conversation.owner_user_id == owner_user_id
                and conversation.provider == provider
                and conversation.channel == channel
            ):
                return conversation
        if external_thread_id:
            conversation = await self.find_conversation_by_thread(
                tenant_id,
                owner_user_id=owner_user_id,
                provider=provider,
                channel=channel,
                external_thread_id=external_thread_id,
            )
            if conversation is not None:
                return conversation
        if reply_to_id:
            return await self.find_conversation_by_reply(
                tenant_id,
                owner_user_id=owner_user_id,
                provider=provider,
                channel=channel,
                reply_to_id=reply_to_id,
            )
        return None

    async def add_participant(
        self,
        tenant_id: UUID,
        *,
        conversation_id: UUID,
        user_id: UUID | None = None,
        external_identity: str | None = None,
        display_name: str | None = None,
        role: str = "participant",
        metadata: Mapping[str, Any] | None = None,
        participant_id: UUID | None = None,
    ) -> ConversationParticipant:
        row = ConversationParticipant(
            id=participant_id or uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            user_id=user_id,
            external_identity=external_identity,
            display_name=display_name,
            role=role,
            metadata_json=dict(metadata or {}),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_participants(
        self,
        tenant_id: UUID,
        conversation_id: UUID,
    ) -> list[ConversationParticipant]:
        result = await self.session.execute(
            select(ConversationParticipant)
            .where(
                ConversationParticipant.tenant_id == tenant_id,
                ConversationParticipant.conversation_id == conversation_id,
            )
            .order_by(ConversationParticipant.created_at)
        )
        return list(result.scalars())

    async def append_message(
        self,
        tenant_id: UUID,
        *,
        conversation_id: UUID,
        text: str,
        sender: str = "",
        direction: str = "inbound",
        provider: str = "internal",
        channel: Channel = Channel.TEST,
        external_message_id: str | None = None,
        external_thread_id: str | None = None,
        sender_user_id: UUID | None = None,
        recipients: Sequence[str] = (),
        attachments: Sequence[Mapping[str, Any]] = (),
        reply_to_external_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        occurred_at: datetime | None = None,
        message_id: UUID | None = None,
    ) -> Message:
        row = Message(
            id=message_id or uuid4(),
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            sender_user_id=sender_user_id,
            direction=direction,
            provider=provider,
            channel=channel,
            external_message_id=external_message_id,
            external_thread_id=external_thread_id,
            sender=sender,
            recipients=list(recipients),
            text=text,
            attachments=[dict(attachment) for attachment in attachments],
            reply_to_external_id=reply_to_external_id,
            metadata_json=dict(metadata or {}),
            occurred_at=_utc(occurred_at, "occurred_at") or datetime.now(UTC),
        )
        self.session.add(row)
        conversation = await self._required(Conversation, tenant_id, conversation_id)
        conversation.last_message_at = row.occurred_at
        conversation.updated_at = datetime.now(UTC)
        await self.session.flush()
        return row

    async def list_messages(
        self,
        tenant_id: UUID,
        conversation_id: UUID,
        *,
        limit: int = 100,
    ) -> list[Message]:
        result = await self.session.execute(
            select(Message)
            .where(Message.tenant_id == tenant_id, Message.conversation_id == conversation_id)
            .order_by(Message.occurred_at, Message.created_at)
            .limit(limit)
        )
        return list(result.scalars())

    async def create_trip(
        self,
        tenant_id: UUID,
        *,
        owner_user_id: UUID,
        name: str,
        starts_on: date,
        ends_on: date,
        destination: str | None = None,
        timezone: str = "UTC",
        status: TripStatus = TripStatus.PLANNED,
        member_user_ids: Sequence[UUID] = (),
        trip_id: UUID | None = None,
    ) -> Trip:
        if ends_on < starts_on:
            raise ValueError("ends_on must be on or after starts_on")
        # Identity projection and context initialization are part of trip creation;
        # compiler reads deliberately do not perform either operation.
        from vayca_agent.services.social import ensure_user_person

        owner_person = await ensure_user_person(self, tenant_id, owner_user_id)
        space = SharedSpace(
            id=uuid4(),
            tenant_id=tenant_id,
            type="trip",
            visibility="private",
        )
        self.session.add(space)
        await self.session.flush()
        row = Trip(
            id=trip_id or uuid4(),
            tenant_id=tenant_id,
            owner_user_id=owner_user_id,
            shared_space_id=space.id,
            name=name,
            destination=destination,
            starts_on=starts_on,
            ends_on=ends_on,
            timezone=timezone,
            status=status,
        )
        self.session.add(row)
        await self.session.flush()
        self.session.add(
            ContextMembership(
                id=uuid4(),
                tenant_id=tenant_id,
                space_id=space.id,
                person_id=owner_person.id,
                role="owner",
                status="active",
            )
        )
        for member_user_id in dict.fromkeys(member_user_ids):
            if member_user_id == owner_user_id:
                continue
            member_person = await ensure_user_person(self, tenant_id, member_user_id)
            self.session.add(
                TripMember(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    trip_id=row.id,
                    user_id=member_user_id,
                    role="member",
                )
            )
            self.session.add(
                ContextMembership(
                    id=uuid4(),
                    tenant_id=tenant_id,
                    space_id=space.id,
                    person_id=member_person.id,
                    role="member",
                    status="active",
                )
            )
        await self.session.flush()
        return row

    async def get_trip(self, tenant_id: UUID, trip_id: UUID) -> Trip | None:
        return await self._get(Trip, tenant_id, trip_id)

    async def list_trips(
        self, tenant_id: UUID, *, owner_user_id: UUID | None = None, limit: int | None = None
    ) -> list[Trip]:
        statement = select(Trip).where(Trip.tenant_id == tenant_id)
        if owner_user_id is not None:
            statement = statement.where(Trip.owner_user_id == owner_user_id)
        statement = statement.order_by(Trip.starts_on, Trip.created_at)
        if limit is not None:
            statement = statement.limit(limit)
        result = await self.session.execute(statement)
        return list(result.scalars())

    async def create_vision_board(
        self,
        tenant_id: UUID,
        *,
        owner_user_id: UUID,
        name: str,
        normalized_name: str,
        destination: str | None = None,
        description: str = "",
        board_id: UUID | None = None,
    ) -> VisionBoard:
        row = VisionBoard(
            id=board_id or uuid4(),
            tenant_id=tenant_id,
            owner_user_id=owner_user_id,
            name=name,
            normalized_name=normalized_name,
            destination=destination,
            description=description,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_vision_board(self, tenant_id: UUID, board_id: UUID) -> VisionBoard | None:
        return await self._get(VisionBoard, tenant_id, board_id)

    async def get_vision_board_by_name(
        self, tenant_id: UUID, owner_user_id: UUID, normalized_name: str
    ) -> VisionBoard | None:
        return await self.session.scalar(
            select(VisionBoard).where(
                VisionBoard.tenant_id == tenant_id,
                VisionBoard.owner_user_id == owner_user_id,
                VisionBoard.normalized_name == normalized_name,
            )
        )

    async def list_vision_boards(
        self, tenant_id: UUID, *, owner_user_id: UUID, limit: int = 100
    ) -> list[tuple[VisionBoard, int]]:
        result = await self.session.execute(
            select(VisionBoard, func.count(VisionBoardItem.id))
            .outerjoin(
                VisionBoardItem,
                (VisionBoardItem.tenant_id == VisionBoard.tenant_id)
                & (VisionBoardItem.board_id == VisionBoard.id),
            )
            .where(
                VisionBoard.tenant_id == tenant_id,
                VisionBoard.owner_user_id == owner_user_id,
            )
            .group_by(VisionBoard.id)
            .order_by(VisionBoard.updated_at.desc(), VisionBoard.created_at.desc())
            .limit(limit)
        )
        return [(board, int(count)) for board, count in result.all()]

    async def list_vision_board_items(
        self, tenant_id: UUID, board_id: UUID, *, limit: int = 500
    ) -> list[VisionBoardItem]:
        result = await self.session.execute(
            select(VisionBoardItem)
            .where(
                VisionBoardItem.tenant_id == tenant_id,
                VisionBoardItem.board_id == board_id,
            )
            .order_by(VisionBoardItem.position, VisionBoardItem.created_at)
            .limit(limit)
        )
        return list(result.scalars())

    async def get_vision_board_item(
        self, tenant_id: UUID, board_id: UUID, item_id: UUID
    ) -> VisionBoardItem | None:
        return await self.session.scalar(
            select(VisionBoardItem).where(
                VisionBoardItem.tenant_id == tenant_id,
                VisionBoardItem.board_id == board_id,
                VisionBoardItem.id == item_id,
            )
        )

    async def create_vision_board_item(
        self,
        tenant_id: UUID,
        *,
        board_id: UUID,
        title: str,
        source_url: str | None = None,
        source_type: str = "manual",
        location: str | None = None,
        note: str = "",
        preview_image_url: str | None = None,
        canonical_place_id: UUID | None = None,
        metadata: Mapping[str, Any] | None = None,
        item_id: UUID | None = None,
    ) -> tuple[VisionBoardItem, bool]:
        position = await self.session.scalar(
            select(func.coalesce(func.max(VisionBoardItem.position), -1) + 1).where(
                VisionBoardItem.tenant_id == tenant_id,
                VisionBoardItem.board_id == board_id,
            )
        )
        values = {
            "id": item_id or uuid4(),
            "tenant_id": tenant_id,
            "board_id": board_id,
            "title": title,
            "source_url": source_url,
            "source_type": source_type,
            "location": location,
            "note": note,
            "preview_image_url": preview_image_url,
            "canonical_place_id": canonical_place_id,
            "position": int(position or 0),
            "metadata_json": dict(metadata or {}),
        }
        if source_url is not None:
            return await self._insert_idempotent(
                VisionBoardItem,
                values,
                ("tenant_id", "board_id", "source_url"),
            )
        row = VisionBoardItem(**values)
        self.session.add(row)
        await self.session.flush()
        return row, True

    async def delete_vision_board_item(self, row: VisionBoardItem) -> None:
        await self.session.delete(row)
        await self.session.flush()

    async def find_trips_by_clues(self, tenant_id, user_id, clues):
        statement = select(Trip).where(Trip.tenant_id == tenant_id, Trip.owner_user_id == user_id)
        for kind, values in clues:
            if kind == "airport":
                condition = or_(
                    TripItem.metadata_json["departure_airport"].as_string().in_(values),
                    TripItem.metadata_json["arrival_airport"].as_string().in_(values),
                )
            elif kind == "destination":
                names = [str(value).casefold() for value in values]
                airports = [str(value).upper() for value in values]
                item_match = Trip.id.in_(
                    select(TripItem.trip_id).where(
                        TripItem.tenant_id == tenant_id,
                        or_(
                            TripItem.metadata_json["departure_airport"].as_string().in_(airports),
                            TripItem.metadata_json["arrival_airport"].as_string().in_(airports),
                        ),
                    )
                )
                condition = or_(
                    *(
                        func.lower(column).contains(value)
                        for value in names
                        for column in (Trip.destination, Trip.name)
                    ),
                    item_match,
                )
            else:
                condition = func.upper(func.replace(TripItem.external_id, " ", "")).in_(values)
            statement = statement.where(
                condition
                if kind == "destination"
                else Trip.id.in_(
                    select(TripItem.trip_id).where(TripItem.tenant_id == tenant_id, condition)
                )
            )
        return list(
            (
                await self.session.execute(
                    statement.order_by(Trip.starts_on, Trip.created_at).limit(2)
                )
            ).scalars()
        )

    async def search_booking_evidence(self, tenant_id, user_id, trip_id, query):
        # ponytail: search JSON; add an indexed fragment table when profiling warrants it.
        result = await self.session.execute(
            text("""
            WITH fragments AS (
                SELECT DISTINCT m.id AS message_id, m.occurred_at, e.value->>'excerpt' AS excerpt
                FROM messages m
                CROSS JOIN LATERAL jsonb_array_elements(
                    CASE WHEN jsonb_typeof(m.metadata->'reservation_extractions') = 'array'
                    THEN m.metadata->'reservation_extractions' ELSE '[]'::jsonb END
                ) x
                CROSS JOIN LATERAL jsonb_array_elements(
                    CASE WHEN jsonb_typeof(x.value->'evidence') = 'array'
                    THEN x.value->'evidence' ELSE '[]'::jsonb END
                ) e
                WHERE m.tenant_id = :tenant_id AND m.sender_user_id = :user_id
                AND EXISTS (
                    SELECT 1 FROM trip_items i JOIN trips t
                    ON t.tenant_id = i.tenant_id AND t.id = i.trip_id
                    WHERE i.tenant_id = :tenant_id AND i.trip_id = :trip_id
                    AND t.owner_user_id = :user_id
                    AND i.metadata->>'source_message_id' = m.id::text
                    AND i.external_id = x.value->>'external_id'
                )
            ), search AS (SELECT websearch_to_tsquery('english', :query) AS q)
            SELECT message_id, occurred_at,
                ts_headline('english', excerpt, q,
                    'StartSel=*, StopSel=*, MaxWords=60, MinWords=15') AS excerpt
            FROM fragments, search
            WHERE to_tsvector('english', coalesce(excerpt, '')) @@ q
            ORDER BY ts_rank_cd(to_tsvector('english', excerpt), q) DESC,
                occurred_at DESC, message_id
            LIMIT 3
        """),
            {"tenant_id": tenant_id, "user_id": user_id, "trip_id": trip_id, "query": query},
        )
        return list(result.mappings())

    async def get_pending_trip_message(self, tenant_id, user_id):
        return (
            await self.session.execute(
                select(Message)
                .where(
                    Message.tenant_id == tenant_id,
                    Message.sender_user_id == user_id,
                    Message.metadata_json["pending_trip_assignment"].as_string().is_not(None),
                )
                .order_by(Message.created_at)
                .limit(1)
            )
        ).scalar_one_or_none()

    async def list_trip_members(self, tenant_id: UUID, trip_id: UUID) -> list[TripMember]:
        result = await self.session.execute(
            select(TripMember)
            .where(TripMember.tenant_id == tenant_id, TripMember.trip_id == trip_id)
            .order_by(TripMember.created_at)
        )
        return list(result.scalars())

    async def add_trip_member(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        user_id: UUID,
        role: str = "member",
        membership_id: UUID | None = None,
    ) -> TripMember:
        row = TripMember(
            id=membership_id or uuid4(),
            tenant_id=tenant_id,
            trip_id=trip_id,
            user_id=user_id,
            role=role,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_or_create_trip_traveler(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        display_name: str,
        metadata: Mapping[str, Any] | None = None,
        traveler_id: UUID | None = None,
    ) -> tuple[TripTraveler, bool]:
        normalized_display = " ".join(display_name.split())
        if not normalized_display:
            raise ValueError("traveler display_name is required")
        return await self._insert_idempotent(
            TripTraveler,
            {
                "id": traveler_id or uuid4(),
                "tenant_id": tenant_id,
                "trip_id": trip_id,
                "display_name": normalized_display,
                "normalized_name": normalized_display.casefold(),
                "metadata_json": dict(metadata or {}),
            },
            ("tenant_id", "trip_id", "normalized_name"),
        )

    async def list_trip_travelers(self, tenant_id: UUID, trip_id: UUID) -> list[TripTraveler]:
        result = await self.session.execute(
            select(TripTraveler)
            .where(TripTraveler.tenant_id == tenant_id, TripTraveler.trip_id == trip_id)
            .order_by(TripTraveler.display_name, TripTraveler.created_at)
        )
        return list(result.scalars())

    async def link_trip_item_traveler(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        trip_item_id: UUID,
        traveler_id: UUID,
        role: str = "passenger",
        metadata: Mapping[str, Any] | None = None,
        assignment_id: UUID | None = None,
    ) -> tuple[TripItemTraveler, bool]:
        return await self._insert_idempotent(
            TripItemTraveler,
            {
                "id": assignment_id or uuid4(),
                "tenant_id": tenant_id,
                "trip_id": trip_id,
                "trip_item_id": trip_item_id,
                "traveler_id": traveler_id,
                "role": role,
                "metadata_json": dict(metadata or {}),
            },
            ("tenant_id", "trip_id", "trip_item_id", "traveler_id"),
        )

    async def list_trip_item_travelers(
        self, tenant_id: UUID, trip_id: UUID
    ) -> list[TripItemTraveler]:
        result = await self.session.execute(
            select(TripItemTraveler)
            .where(
                TripItemTraveler.tenant_id == tenant_id,
                TripItemTraveler.trip_id == trip_id,
            )
            .order_by(TripItemTraveler.created_at)
        )
        return list(result.scalars())

    async def create_trip_item(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        kind: TripItemKind,
        title: str,
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
        timezone: str | None = None,
        location: str | None = None,
        provider: str | None = None,
        external_id: str | None = None,
        confirmation_code: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        item_id: UUID | None = None,
    ) -> TripItem:
        starts_at = _utc(starts_at, "starts_at")
        ends_at = _utc(ends_at, "ends_at")
        if starts_at and ends_at and ends_at < starts_at:
            raise ValueError("ends_at must be after starts_at")
        row = TripItem(
            id=item_id or uuid4(),
            tenant_id=tenant_id,
            trip_id=trip_id,
            kind=kind,
            title=title,
            starts_at=starts_at,
            ends_at=ends_at,
            timezone=timezone,
            location=location,
            provider=provider,
            external_id=external_id,
            confirmation_code=confirmation_code,
            metadata_json=dict(metadata or {}),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_trip_item(self, tenant_id: UUID, item_id: UUID) -> TripItem | None:
        return await self._get(TripItem, tenant_id, item_id)

    async def list_trip_items(self, tenant_id: UUID, trip_id: UUID) -> list[TripItem]:
        result = await self.session.execute(
            select(TripItem)
            .where(TripItem.tenant_id == tenant_id, TripItem.trip_id == trip_id)
            .order_by(TripItem.starts_at, TripItem.created_at)
        )
        return list(result.scalars())

    async def create_trip_dependency(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        source_item_id: UUID,
        target_item_id: UUID,
        relationship: DependencyType,
        buffer_minutes: int | None = None,
        dependency_id: UUID | None = None,
    ) -> TripDependency:
        row = TripDependency(
            id=dependency_id or uuid4(),
            tenant_id=tenant_id,
            trip_id=trip_id,
            source_item_id=source_item_id,
            target_item_id=target_item_id,
            relationship=relationship,
            buffer_minutes=buffer_minutes,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_trip_dependencies(
        self,
        tenant_id: UUID,
        trip_id: UUID,
    ) -> list[TripDependency]:
        result = await self.session.execute(
            select(TripDependency)
            .where(TripDependency.tenant_id == tenant_id, TripDependency.trip_id == trip_id)
            .order_by(TripDependency.created_at)
        )
        return list(result.scalars())

    async def create_preference(
        self,
        tenant_id: UUID,
        *,
        user_id: UUID,
        preference_key: str,
        value: Mapping[str, Any],
        source: str | None = None,
        preference_id: UUID | None = None,
    ) -> Preference:
        row = Preference(
            id=preference_id or uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            preference_key=preference_key,
            value=dict(value),
            source=source,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_preference(
        self,
        tenant_id: UUID,
        *,
        user_id: UUID,
        preference_key: str,
    ) -> Preference | None:
        result = await self.session.execute(
            select(Preference).where(
                Preference.tenant_id == tenant_id,
                Preference.user_id == user_id,
                Preference.preference_key == preference_key,
            )
        )
        return result.scalar_one_or_none()

    async def set_preference(self, tenant_id, *, user_id, preference_key, value, source):
        insert = (
            postgres_insert
            if self.session.get_bind().dialect.name == "postgresql"
            else sqlite_insert
        )
        statement = insert(Preference).values(
            id=uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            preference_key=preference_key,
            value=dict(value),
            source=source,
        )
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=["tenant_id", "user_id", "preference_key"],
                set_={"value": dict(value), "source": source, "updated_at": datetime.now(UTC)},
            )
        )

    async def create_travel_policy(
        self,
        tenant_id: UUID,
        *,
        name: str,
        rules: Mapping[str, Any],
        user_id: UUID | None = None,
        enabled: bool = True,
        version: int = 1,
        policy_id: UUID | None = None,
    ) -> TravelPolicy:
        row = TravelPolicy(
            id=policy_id or uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            name=name,
            rules=dict(rules),
            enabled=enabled,
            version=version,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_travel_policies(
        self,
        tenant_id: UUID,
        *,
        user_id: UUID | None = None,
        enabled_only: bool = False,
    ) -> list[TravelPolicy]:
        statement = select(TravelPolicy).where(TravelPolicy.tenant_id == tenant_id)
        if user_id is not None:
            statement = statement.where(
                (TravelPolicy.user_id == user_id) | (TravelPolicy.user_id.is_(None))
            )
        if enabled_only:
            statement = statement.where(TravelPolicy.enabled.is_(True))
        result = await self.session.execute(statement.order_by(TravelPolicy.name))
        return list(result.scalars())

    async def get_active_travel_policy(
        self,
        tenant_id: UUID,
        *,
        name: str,
        user_id: UUID | None = None,
    ) -> TravelPolicy | None:
        result = await self.session.execute(
            select(TravelPolicy).where(
                TravelPolicy.tenant_id == tenant_id,
                TravelPolicy.name == name,
                TravelPolicy.enabled.is_(True),
                (TravelPolicy.user_id == user_id) | (TravelPolicy.user_id.is_(None)),
            )
        )
        return result.scalars().first()

    async def record_webhook_event(
        self,
        tenant_id: UUID,
        *,
        provider: str,
        webhook_id: str,
        event_type: str | None = None,
        payload: Mapping[str, Any] | None = None,
        received_at: datetime | None = None,
    ) -> tuple[WebhookEvent, bool]:
        values = {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "provider": provider,
            "webhook_id": webhook_id,
            "event_type": event_type,
            "payload": dict(payload or {}),
            "received_at": _utc(received_at, "received_at") or datetime.now(UTC),
        }
        row, inserted = await self._insert_idempotent(
            WebhookEvent, values, ("tenant_id", "provider", "webhook_id")
        )
        return row, inserted

    async def get_webhook_event(
        self,
        tenant_id: UUID,
        *,
        provider: str,
        webhook_id: str,
    ) -> WebhookEvent | None:
        result = await self.session.execute(
            select(WebhookEvent).where(
                WebhookEvent.tenant_id == tenant_id,
                WebhookEvent.provider == provider,
                WebhookEvent.webhook_id == webhook_id,
            )
        )
        return result.scalar_one_or_none()

    async def record_external_event(
        self,
        tenant_id: UUID,
        *,
        event_type: str,
        source_provider: str,
        external_event_id: str,
        payload: Mapping[str, Any] | None = None,
        trip_id: UUID | None = None,
        user_id: UUID | None = None,
        graph_thread_id: str | None = None,
        received_at: datetime | None = None,
        occurred_at: datetime | None = None,
    ) -> tuple[ExternalEvent, bool]:
        values = {
            "id": uuid4(),
            "tenant_id": tenant_id,
            "event_type": event_type,
            "source_provider": source_provider,
            "external_event_id": external_event_id,
            "payload": dict(payload or {}),
            "trip_id": trip_id,
            "user_id": user_id,
            "graph_thread_id": graph_thread_id,
            "received_at": _utc(received_at, "received_at") or datetime.now(UTC),
            "occurred_at": _utc(occurred_at, "occurred_at") or datetime.now(UTC),
        }
        row, inserted = await self._insert_idempotent(
            ExternalEvent,
            values,
            ("tenant_id", "source_provider", "external_event_id"),
        )
        return row, inserted

    async def get_external_event(
        self,
        tenant_id: UUID,
        *,
        source_provider: str,
        external_event_id: str,
    ) -> ExternalEvent | None:
        result = await self.session.execute(
            select(ExternalEvent).where(
                ExternalEvent.tenant_id == tenant_id,
                ExternalEvent.source_provider == source_provider,
                ExternalEvent.external_event_id == external_event_id,
            )
        )
        return result.scalar_one_or_none()

    async def mark_external_event(
        self,
        tenant_id: UUID,
        event_id: UUID,
        *,
        status: EventProcessingStatus,
        graph_thread_id: str | None = None,
        error: str | None = None,
        processed_at: datetime | None = None,
    ) -> ExternalEvent:
        values: dict[str, Any] = {
            "processing_status": status,
            "error": error,
            "processed_at": _utc(processed_at, "processed_at"),
            "updated_at": datetime.now(UTC),
        }
        if graph_thread_id is not None:
            values["graph_thread_id"] = graph_thread_id
        if status in {EventProcessingStatus.PROCESSED, EventProcessingStatus.FAILED}:
            values["processed_at"] = values["processed_at"] or datetime.now(UTC)
        result = await self.session.execute(
            update(ExternalEvent)
            .where(ExternalEvent.tenant_id == tenant_id, ExternalEvent.id == event_id)
            .values(**values)
            .returning(ExternalEvent)
        )
        row = result.scalar_one_or_none()
        if row is None:
            raise NotFoundError(f"external event {event_id} is not in tenant scope")
        return row

    async def create_proposed_action(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        action_type: ActionType,
        title: str,
        description: str,
        rationale: str = "",
        parameters: Mapping[str, Any] | None = None,
        requires_approval: bool = False,
        idempotency_key: str,
        target_item_id: UUID | None = None,
        triggering_event_id: UUID | None = None,
        estimated_cost: Decimal | None = None,
        currency: str | None = None,
        reversible: bool = False,
        status: str = "proposed",
        action_id: UUID | None = None,
    ) -> ProposedAction:
        row = ProposedAction(
            id=action_id or uuid4(),
            tenant_id=tenant_id,
            trip_id=trip_id,
            action_type=action_type,
            target_item_id=target_item_id,
            title=title,
            description=description,
            rationale=rationale,
            parameters=dict(parameters or {}),
            requires_approval=requires_approval,
            idempotency_key=idempotency_key,
            triggering_event_id=triggering_event_id,
            estimated_cost=estimated_cost,
            currency=currency,
            reversible=reversible,
            status=status,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_proposed_action(
        self,
        tenant_id: UUID,
        action_id: UUID,
    ) -> ProposedAction | None:
        return await self._get(ProposedAction, tenant_id, action_id)

    async def get_proposed_action_by_idempotency(
        self,
        tenant_id: UUID,
        idempotency_key: str,
    ) -> ProposedAction | None:
        result = await self.session.execute(
            select(ProposedAction).where(
                ProposedAction.tenant_id == tenant_id,
                ProposedAction.idempotency_key == idempotency_key,
            )
        )
        return result.scalar_one_or_none()

    async def create_approval(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        proposed_action_id: UUID,
        requested_by_user_id: UUID | None = None,
        graph_thread_id: str = "",
        approval_id: UUID | None = None,
    ) -> Approval:
        row = Approval(
            id=approval_id or uuid4(),
            tenant_id=tenant_id,
            trip_id=trip_id,
            proposed_action_id=proposed_action_id,
            requested_by_user_id=requested_by_user_id,
            graph_thread_id=graph_thread_id,
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_approval(self, tenant_id: UUID, approval_id: UUID) -> Approval | None:
        return await self._get(Approval, tenant_id, approval_id)

    async def get_approval_by_id(self, tenant_id: UUID, approval_id: UUID) -> Approval | None:
        """API-facing tenant-scoped approval lookup."""

        return await self.get_approval(tenant_id, approval_id)

    async def ensure_approval(
        self,
        tenant_id: UUID,
        *,
        trip_id: UUID,
        proposed_action_id: UUID,
        graph_thread_id: str,
        requested_by_user_id: UUID | None = None,
        approval_id: UUID | None = None,
    ) -> Approval:
        """Create one approval and retain its graph thread across retries."""

        row, inserted = await self._insert_idempotent(
            Approval,
            {
                "id": approval_id or uuid4(),
                "tenant_id": tenant_id,
                "trip_id": trip_id,
                "proposed_action_id": proposed_action_id,
                "requested_by_user_id": requested_by_user_id,
                "graph_thread_id": graph_thread_id,
            },
            ("tenant_id", "proposed_action_id"),
        )
        if not inserted and graph_thread_id and row.graph_thread_id != graph_thread_id:
            row.graph_thread_id = graph_thread_id
            row.updated_at = datetime.now(UTC)
            await self.session.flush()
        return row

    async def resolve_approval(
        self,
        tenant_id: UUID,
        approval_id: UUID,
        *,
        status: ApprovalStatus,
        response: str | None = None,
        responded_by_user_id: UUID | None = None,
        responded_at: datetime | None = None,
    ) -> Approval:
        if status is ApprovalStatus.PENDING:
            raise ValueError("approval resolution status must not be pending")
        result = await self.session.execute(
            update(Approval)
            .where(
                Approval.tenant_id == tenant_id,
                Approval.id == approval_id,
                Approval.status == ApprovalStatus.PENDING,
            )
            .values(
                status=status,
                response=response,
                responded_by_user_id=responded_by_user_id,
                responded_at=_utc(responded_at, "responded_at") or datetime.now(UTC),
                updated_at=datetime.now(UTC),
            )
            .returning(Approval)
        )
        row = result.scalar_one_or_none()
        if row is not None:
            return row
        existing = await self.get_approval(tenant_id, approval_id)
        if existing is None:
            raise NotFoundError(f"approval {approval_id} is not in tenant scope")
        raise ApprovalAlreadyResolvedError(
            f"approval {approval_id} is already {existing.status.value}"
        )

    async def get_or_create_execution(
        self,
        tenant_id: UUID,
        *,
        proposed_action_id: UUID,
        idempotency_key: str,
        execution_id: UUID | None = None,
    ) -> tuple[ExecutionRecord, bool]:
        row, inserted = await self._insert_idempotent(
            ExecutionRecord,
            {
                "id": execution_id or uuid4(),
                "tenant_id": tenant_id,
                "proposed_action_id": proposed_action_id,
                "idempotency_key": idempotency_key,
            },
            ("tenant_id", "idempotency_key"),
        )
        return row, inserted

    async def create_execution(
        self,
        tenant_id: UUID,
        *,
        proposed_action_id: UUID,
        idempotency_key: str,
        execution_id: UUID | None = None,
    ) -> ExecutionRecord:
        row, _ = await self.get_or_create_execution(
            tenant_id,
            proposed_action_id=proposed_action_id,
            idempotency_key=idempotency_key,
            execution_id=execution_id,
        )
        return row

    async def get_execution(
        self,
        tenant_id: UUID,
        execution_id: UUID,
    ) -> ExecutionRecord | None:
        return await self._get(ExecutionRecord, tenant_id, execution_id)

    async def get_execution_by_idempotency(
        self,
        tenant_id: UUID,
        idempotency_key: str,
    ) -> ExecutionRecord | None:
        result = await self.session.execute(
            select(ExecutionRecord).where(
                ExecutionRecord.tenant_id == tenant_id,
                ExecutionRecord.idempotency_key == idempotency_key,
            )
        )
        return result.scalar_one_or_none()

    async def update_execution(
        self,
        tenant_id: UUID,
        execution_id: UUID,
        *,
        status: ExecutionStatus,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
        external_reference: str | None = None,
        result: Mapping[str, Any] | None = None,
        error: str | None = None,
    ) -> ExecutionRecord:
        values: dict[str, Any] = {
            "status": status,
            "updated_at": datetime.now(UTC),
        }
        if started_at is not None:
            values["started_at"] = _utc(started_at, "started_at")
        if completed_at is not None:
            values["completed_at"] = _utc(completed_at, "completed_at")
        if external_reference is not None:
            values["external_reference"] = external_reference
        if result is not None:
            values["result"] = dict(result)
        if error is not None:
            values["error"] = error
        query_result = await self.session.execute(
            update(ExecutionRecord)
            .where(ExecutionRecord.tenant_id == tenant_id, ExecutionRecord.id == execution_id)
            .values(**values)
            .returning(ExecutionRecord)
        )
        row = query_result.scalar_one_or_none()
        if row is None:
            raise NotFoundError(f"execution {execution_id} is not in tenant scope")
        return row

    async def create_audit_log(
        self,
        tenant_id: UUID,
        *,
        event_type: str,
        entity_type: str,
        entity_id: UUID | None = None,
        actor_user_id: UUID | None = None,
        details: Mapping[str, Any] | None = None,
        audit_id: UUID | None = None,
    ) -> AuditLog:
        row = AuditLog(
            id=audit_id or uuid4(),
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            details=dict(details or {}),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def create_monitoring_subscription(
        self,
        tenant_id: UUID,
        *,
        provider: str,
        subject: str,
        trip_id: UUID | None = None,
        user_id: UUID | None = None,
        status: str = "active",
        interval_seconds: int = 900,
        next_check_at: datetime | None = None,
        metadata: Mapping[str, Any] | None = None,
        subscription_id: UUID | None = None,
    ) -> MonitoringSubscription:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        row = MonitoringSubscription(
            id=subscription_id or uuid4(),
            tenant_id=tenant_id,
            provider=provider,
            subject=subject,
            trip_id=trip_id,
            user_id=user_id,
            status=status,
            interval_seconds=interval_seconds,
            next_check_at=_utc(next_check_at, "next_check_at"),
            metadata_json=dict(metadata or {}),
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_due_monitoring(
        self,
        tenant_id: UUID,
        *,
        at: datetime | None = None,
        limit: int = 100,
    ) -> list[MonitoringSubscription]:
        now = _utc(at, "at") or datetime.now(UTC)
        result = await self.session.execute(
            select(MonitoringSubscription)
            .where(
                MonitoringSubscription.tenant_id == tenant_id,
                MonitoringSubscription.status == "active",
                MonitoringSubscription.next_check_at <= now,
            )
            .order_by(MonitoringSubscription.next_check_at)
            .limit(limit)
        )
        return list(result.scalars())

    async def record_monitoring_observation(
        self,
        tenant_id: UUID,
        *,
        subscription_id: UUID,
        status: str,
        source: str,
        payload: Mapping[str, Any] | None = None,
        fingerprint: str | None = None,
        observed_at: datetime | None = None,
        observation_id: UUID | None = None,
    ) -> tuple[MonitoringObservation, bool]:
        values = {
            "id": observation_id or uuid4(),
            "tenant_id": tenant_id,
            "subscription_id": subscription_id,
            "status": status,
            "source": source,
            "payload": dict(payload or {}),
            "fingerprint": fingerprint,
            "observed_at": _utc(observed_at, "observed_at") or datetime.now(UTC),
        }
        if fingerprint is None:
            row = MonitoringObservation(**values)
            self.session.add(row)
            await self.session.flush()
            return row, True
        return await self._insert_idempotent(
            MonitoringObservation,
            values,
            ("tenant_id", "subscription_id", "fingerprint"),
        )

    async def add_record(self, tenant_id: UUID, record: Any) -> Any:
        """Persist an existing domain record after checking its tenant scope."""

        record_tenant_id = getattr(record, "tenant_id", None)
        if record_tenant_id != tenant_id:
            raise TenantScopeError("record tenant_id does not match repository scope")
        if isinstance(record, UserContract):
            return await self.create_user(
                tenant_id,
                display_name=record.display_name,
                timezone=record.timezone,
                home_airport=record.home_airport,
                user_id=record.id,
            )
        if isinstance(record, TripContract):
            return await self.create_trip(
                tenant_id,
                owner_user_id=record.owner_user_id,
                name=record.name,
                starts_on=record.starts_on,
                ends_on=record.ends_on,
                destination=None,
                timezone=record.timezone,
                status=record.status,
                member_user_ids=record.member_user_ids,
                trip_id=record.id,
            )
        if isinstance(record, TripItemContract):
            return await self.create_trip_item(
                tenant_id,
                trip_id=record.trip_id,
                kind=record.kind,
                title=record.title,
                starts_at=record.starts_at,
                ends_at=record.ends_at,
                timezone=record.timezone,
                location=record.location,
                provider=record.provider,
                external_id=record.external_id,
                confirmation_code=record.confirmation_code,
                metadata=record.metadata,
                item_id=record.id,
            )
        if isinstance(record, TripDependencyContract):
            return await self.create_trip_dependency(
                tenant_id,
                trip_id=record.trip_id,
                source_item_id=record.source_item_id,
                target_item_id=record.target_item_id,
                relationship=record.relationship,
                buffer_minutes=record.buffer_minutes,
                dependency_id=record.id,
            )
        if isinstance(record, ExternalEventContract):
            row, _ = await self.record_external_event(
                tenant_id,
                event_type=record.event_type,
                source_provider=record.source_provider,
                external_event_id=record.external_event_id,
                payload=record.payload,
                trip_id=record.trip_id,
                user_id=record.user_id,
                graph_thread_id=record.graph_thread_id,
                received_at=record.received_at,
                occurred_at=record.occurred_at,
            )
            return row
        if isinstance(record, ProposedActionContract):
            return await self.create_proposed_action(
                tenant_id,
                trip_id=record.trip_id,
                action_type=record.action_type,
                target_item_id=record.target_item_id,
                title=record.title,
                description=record.description,
                rationale=record.rationale,
                parameters=record.parameters,
                requires_approval=record.requires_approval,
                idempotency_key=record.idempotency_key,
                action_id=record.id,
            )
        if isinstance(record, ApprovalContract):
            return await self.create_approval(
                tenant_id,
                trip_id=record.trip_id,
                proposed_action_id=record.proposed_action_id,
                requested_by_user_id=record.requested_by_user_id,
                approval_id=record.id,
            )
        if isinstance(record, ExecutionContract):
            return await self.create_execution(
                tenant_id,
                proposed_action_id=record.proposed_action_id,
                idempotency_key=record.idempotency_key,
                execution_id=record.id,
            )
        if isinstance(record, AuditLogContract):
            return await self.create_audit_log(
                tenant_id,
                actor_user_id=record.actor_user_id,
                event_type=record.event_type,
                entity_type=record.entity_type,
                entity_id=record.entity_id,
                details=record.details,
                audit_id=record.id,
            )
        raise TypeError(f"unsupported domain record: {type(record).__name__}")


__all__ = [
    "ApprovalAlreadyResolvedError",
    "NotFoundError",
    "Repository",
    "RepositoryError",
    "TenantScopeError",
    "UnitOfWork",
]
