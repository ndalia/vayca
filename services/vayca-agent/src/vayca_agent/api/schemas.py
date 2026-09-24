"""HTTP request models kept separate from the domain contracts."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)

from vayca_agent.domain.enums import Channel
from vayca_agent.domain.messages import MessageAttachment


class APIRequestModel(BaseModel):
    """Shared permissive input policy for context fields supplied by headers.

    Unknown identity/owner fields are ignored intentionally; the API never
    trusts those values from a request body.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class WhatsAppLinkRequest(APIRequestModel):
    expected_phone: str = Field(pattern=r"^\+?[1-9][0-9]{6,14}$")


class ShareCreateRequest(APIRequestModel):
    mode: Literal["view", "edit"] = "view"
    request_id: UUID | None = None
    permissions: dict[str, bool] = Field(default_factory=dict)
    expires_in_seconds: int = Field(default=30 * 24 * 60 * 60, ge=1, le=90 * 24 * 60 * 60)
    max_claims: int = Field(default=1, ge=1, le=100)
    intended_person_id: UUID | None = None
    recipient_binding: str | None = Field(default=None, max_length=128)
    channel: str = Field(default="link", min_length=1, max_length=32)
    include_dates: bool = False


class ShareClaimRequest(APIRequestModel):
    recipient_binding: str | None = Field(default=None, max_length=128)


class AccessSessionRequest(APIRequestModel):
    mode: Literal["view", "edit"] = "view"
    expires_in_seconds: int = Field(default=30 * 24 * 60 * 60, ge=1, le=90 * 24 * 60 * 60)


class TripCopyRequest(APIRequestModel):
    name: str | None = Field(default=None, max_length=200)
    request_id: UUID = Field(default_factory=uuid4)
    starts_on: date | None = None
    ends_on: date | None = None
    base_area: str | None = Field(default=None, min_length=1, max_length=200)
    pace: Literal["relaxed", "balanced", "full"] | None = None

    @model_validator(mode="after")
    def validate_personalization(self) -> TripCopyRequest:
        values = (self.starts_on, self.ends_on, self.base_area, self.pace)
        if any(value is not None for value in values) and not all(
            value is not None for value in values
        ):
            raise ValueError("Provide travel dates, a base area, and a pace together.")
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValueError("The trip end date must be on or after the start date.")
        return self


class TripJoinRequest(APIRequestModel):
    share_token: str = Field(min_length=1, max_length=100)
    recipient_binding: str | None = Field(default=None, max_length=128)


class TripPersonRequest(APIRequestModel):
    person_id: UUID
    role: str = Field(default="traveler", min_length=1, max_length=32)


class PersonCreateRequest(APIRequestModel):
    display_name: str = Field(min_length=1, max_length=200)
    metadata: dict[str, Any] = Field(default_factory=dict)


class FriendRequestCreate(APIRequestModel):
    recipient_person_id: UUID
    source_trip_id: UUID | None = None
    source_share_grant_id: UUID | None = None


class MessageRequest(APIRequestModel):
    """Message input normalized into an ``IncomingEnvelope``."""

    text: str = Field(default="", max_length=100_000)
    channel: Channel = Channel.APP
    provider: str = Field(default="internal", min_length=1, max_length=100)
    external_message_id: str = Field(
        default_factory=lambda: str(uuid4()),
        min_length=1,
        max_length=300,
        validation_alias=AliasChoices("external_message_id", "message_id"),
    )
    external_thread_id: str | None = Field(default=None, max_length=300)
    thread_id: str | None = Field(default=None, max_length=300)
    conversation_id: UUID | None = None
    trip_id: UUID | None = None
    sender: str = Field(default="api", min_length=1, max_length=500)
    recipients: list[str] = Field(default_factory=list, max_length=100)
    attachments: list[MessageAttachment] = Field(default_factory=list, max_length=100)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = Field(default_factory=dict)
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("attachments")
    @classmethod
    def reject_storage_keys(cls, value: list[MessageAttachment]) -> list[MessageAttachment]:
        if any(attachment.storage_key is not None for attachment in value):
            raise ValueError("storage_key is internal; use an owned attachment_id")
        if any(attachment.external_id is not None for attachment in value):
            raise ValueError(
                "provider media IDs require a verified webhook; use an owned attachment_id"
            )
        return value

    @field_validator("timestamp")
    @classmethod
    def require_aware_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return value.astimezone(UTC)


class EventRequest(APIRequestModel):
    """External event input normalized into an ``ExternalEvent``."""

    event_type: str = Field(min_length=1, max_length=200)
    source_provider: str = Field(default="internal", min_length=1, max_length=100)
    external_event_id: str = Field(
        default_factory=lambda: str(uuid4()),
        min_length=1,
        max_length=300,
        validation_alias=AliasChoices("external_event_id", "event_id"),
    )
    thread_id: str | None = Field(default=None, max_length=300)
    trip_id: UUID | None = None
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("occurred_at")
    @classmethod
    def require_aware_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value.astimezone(UTC)


class ApprovalResponse(APIRequestModel):
    """Human approval response accepted by the resumable graph."""

    approved: bool | None = None
    decision: Literal["approve", "approved", "reject", "rejected"] | None = None
    status: Literal["approve", "approved", "reject", "rejected"] | None = None
    response: str | None = Field(default=None, max_length=10_000)
    reason: str | None = Field(default=None, max_length=10_000)

    @model_validator(mode="after")
    def require_decision(self) -> ApprovalResponse:
        value = self.decision or self.status
        if self.approved is None and value is None:
            raise ValueError("approved or a decision is required")
        if self.approved is None:
            assert value is not None
            self.approved = value in {"approve", "approved"}
        return self

    def resume_value(self) -> dict[str, object]:
        """Return the bounded value consumed by ``Command(resume=...)``."""

        return {
            "approved": bool(self.approved),
            "response": (self.response or self.reason or "")[:10_000],
        }


class AgentLabSessionRequest(APIRequestModel):
    mode: Literal["mock", "live"] = "mock"


class AgentLabEvaluationRequest(APIRequestModel):
    suite_id: str = Field(default="traveler-protected", min_length=1, max_length=120)
    mode: Literal["mock", "ollama", "openai_compare"] = "mock"
    case_ids: list[str] = Field(default_factory=list, max_length=50)
    session_id: UUID | None = None
    calibration_ok: bool = False
    execution_mode: Literal["mock", "live"] = "mock"
    judge_mode: Literal["none", "openai", "ollama"] | None = None
    purpose: Literal["regression", "replay"] = "regression"
    calibration_id: UUID | None = None


class AgentLabComparisonRequest(APIRequestModel):
    session_id: UUID
    baseline_ids: list[UUID] = Field(min_length=1, max_length=100)
    candidate_ids: list[UUID] = Field(min_length=1, max_length=100)
    calibration_id: UUID


class AgentLabCalibrationRequest(APIRequestModel):
    session_id: UUID
    examples: list[dict[str, Any]] = Field(min_length=40, max_length=100)
    dataset_version: str = Field(min_length=1, max_length=120)


class AgentLabRegressionRequest(APIRequestModel):
    session_id: UUID
    expected: dict[str, Any]
    note: str = Field(default="", max_length=1000)
    reviewed: bool = False


class AgentLabReleaseRequest(APIRequestModel):
    session_id: UUID
    status: Literal["merged", "deployed"]
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    review_url: HttpUrl
    deployment_url: HttpUrl | None = None
    rollback_commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")


class AgentLabCandidateDecisionRequest(APIRequestModel):
    session_id: UUID
    note: str = Field(default="", max_length=1000)


class AgentLabMessageRequest(APIRequestModel):
    text: str = Field(min_length=1, max_length=100_000)


class AgentLabMockWebhookRequest(APIRequestModel):
    session_id: UUID | None = None
    sender: str = Field(default="mock:+15550000001", pattern=r"^mock:\+[1-9][0-9]{6,14}$")
    text: str = Field(min_length=1, max_length=100_000)
    message_id: str = Field(default_factory=lambda: f"mock-{uuid4()}", min_length=1, max_length=300)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("timestamp")
    @classmethod
    def require_aware_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone")
        return value.astimezone(UTC)


class AgentLabConsumerReviewSuggestion(APIRequestModel):
    title: str = Field(min_length=1, max_length=200)
    suggestion: str = Field(min_length=1, max_length=10_000)
    evidence: str = Field(min_length=1, max_length=10_000)
    impact: Literal["low", "medium", "high"]
    confidence: float = Field(ge=0, le=1)


class AgentLabLunaConsumerReviewRequest(APIRequestModel):
    idempotency_key: str = Field(min_length=1, max_length=200)
    itinerary_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    model: Literal["gpt-5.6-luna"]
    status: Literal["ready", "blocked", "unavailable"]
    summary: str = Field(min_length=1, max_length=10_000)
    suggestions: list[AgentLabConsumerReviewSuggestion] = Field(default_factory=list, max_length=5)
    reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_review_state(self) -> AgentLabLunaConsumerReviewRequest:
        if self.status == "ready" and not self.suggestions:
            raise ValueError("a ready Luna review requires at least one suggestion")
        if self.status != "ready" and self.suggestions:
            raise ValueError("blocked or unavailable Luna reviews cannot include suggestions")
        if self.status != "ready" and not self.reason:
            raise ValueError("blocked or unavailable Luna reviews require a reason")
        return self


class AgentLabApprovalRequest(APIRequestModel):
    approved: bool
    response: str = Field(default="", max_length=10_000)


class AgentLabFeedbackRequest(APIRequestModel):
    run_id: UUID
    helpful: bool
    correction: str | None = Field(default=None, max_length=10_000)


class AgentLabExportRequest(APIRequestModel):
    expected: dict[str, Any] = Field(default_factory=dict)
    reviewed: bool = False


class AgentLabFailureRegressionRequest(APIRequestModel):
    tenant_id: UUID
    fixture_id: str | None = Field(
        default=None, min_length=1, max_length=120, pattern=r"^[a-z0-9_.-]+$"
    )
    expected: dict[str, Any]
    note: str = Field(default="", max_length=1000)
    reviewed: bool = False


class VaycaLabReplanningRunRequest(APIRequestModel):
    case_id: str = Field(default="delayed_arrival_001", min_length=1, max_length=160)
    mode: Literal["offline", "real"] = "offline"
    model: str | None = Field(default=None, max_length=120)
    confirm_real: bool = False


class VaycaLabReplanningBatchRequest(APIRequestModel):
    seed: int = 7
    count: int = Field(default=3, ge=1, le=10)
    arrival_delay_minutes: list[int] = Field(
        default_factory=lambda: [20, 40, 60], min_length=1, max_length=10
    )
    transfer_minutes: list[int] = Field(default_factory=lambda: [40], min_length=1, max_length=10)
    required_buffer_minutes: list[int] = Field(
        default_factory=lambda: [10], min_length=1, max_length=10
    )
    alternative_available: bool | None = None
    mode: Literal["offline", "real"] = "offline"
    model: str | None = Field(default=None, max_length=120)
    confirm_real: bool = False


__all__ = [
    "ApprovalResponse",
    "AccessSessionRequest",
    "AgentLabApprovalRequest",
    "AgentLabCalibrationRequest",
    "AgentLabCandidateDecisionRequest",
    "AgentLabComparisonRequest",
    "AgentLabEvaluationRequest",
    "AgentLabExportRequest",
    "AgentLabFailureRegressionRequest",
    "AgentLabFeedbackRequest",
    "AgentLabConsumerReviewSuggestion",
    "AgentLabLunaConsumerReviewRequest",
    "AgentLabMessageRequest",
    "AgentLabMockWebhookRequest",
    "AgentLabReleaseRequest",
    "AgentLabRegressionRequest",
    "AgentLabSessionRequest",
    "VaycaLabReplanningBatchRequest",
    "VaycaLabReplanningRunRequest",
    "EventRequest",
    "FriendRequestCreate",
    "MessageRequest",
    "PersonCreateRequest",
    "ShareClaimRequest",
    "ShareCreateRequest",
    "TripCopyRequest",
    "TripJoinRequest",
    "TripPersonRequest",
]
