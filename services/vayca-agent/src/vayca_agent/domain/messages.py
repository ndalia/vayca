"""Normalized inbound and outbound channel messages."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import Field, field_validator

from .base import DomainModel, Metadata
from .enums import Channel


class MessageAttachment(DomainModel):
    attachment_id: UUID | None = None
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=200)
    external_id: str | None = Field(default=None, max_length=500)
    storage_key: str | None = Field(default=None, max_length=500)
    url: str | None = Field(default=None, max_length=2000)
    size_bytes: int | None = Field(default=None, ge=0)


class IncomingEnvelope(DomainModel):
    """Provider-neutral message accepted after webhook authentication."""

    envelope_id: UUID = Field(default_factory=uuid4)
    tenant_id: UUID
    user_id: UUID | None = None
    channel: Channel
    provider: str = Field(min_length=1, max_length=100)
    external_message_id: str = Field(min_length=1, max_length=300)
    external_thread_id: str | None = Field(default=None, max_length=300)
    sender: str = Field(min_length=1, max_length=500)
    recipients: list[str] = Field(default_factory=list)
    text: str = Field(default="", max_length=100_000)
    attachments: list[MessageAttachment] = Field(default_factory=list)
    timestamp: datetime
    metadata: Metadata = Field(default_factory=dict)

    @field_validator("timestamp")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return value.astimezone(UTC)


class OutboundMessage(DomainModel):
    tenant_id: UUID
    channel: Channel
    recipient: str = Field(min_length=1, max_length=500)
    text: str = Field(max_length=100_000)
    thread_id: str | None = Field(default=None, max_length=300)
    reply_to_id: str | None = Field(default=None, max_length=300)
    attachments: list[MessageAttachment] = Field(default_factory=list)
    metadata: Metadata = Field(default_factory=dict)


class SendResult(DomainModel):
    channel: Channel
    external_message_id: str | None = Field(default=None, max_length=300)
    accepted: bool
    provider_response: Metadata = Field(default_factory=dict)
