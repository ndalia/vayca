"""Typed policy decisions used before any action execution."""

from uuid import UUID

from pydantic import Field

from .base import DomainModel
from .enums import PolicyDecisionType


class PolicyDecision(DomainModel):
    proposed_action_id: UUID
    decision: PolicyDecisionType
    reason: str = Field(min_length=1, max_length=10_000)
    rule_id: str | None = Field(default=None, max_length=200)

    @property
    def requires_approval(self) -> bool:
        return self.decision is PolicyDecisionType.REQUIRE_APPROVAL

    @property
    def allowed(self) -> bool:
        return self.decision is PolicyDecisionType.ALLOW


class PolicyContext(DomainModel):
    tenant_id: UUID
    user_id: UUID
    proposed_action_id: UUID
    has_human_approval: bool = False


class PolicyResult(DomainModel):
    decision: PolicyDecision
    explanation: str = Field(default="", max_length=10_000)
