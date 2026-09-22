"""Provider-independent, task-specific context selection. No database or travel imports."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import DomainModel, TenantScopedRecord

ContextTask = Literal["dining", "activity", "itinerary", "flight"]
FactKind = Literal[
    "dietary",
    "cuisine",
    "budget",
    "activity",
    "pace",
    "flight_seat",
    "private_note",
    "recommendation",
    "trust",
]


class TextValue(DomainModel):
    text: str = Field(min_length=1, max_length=500)


class BudgetValue(DomainModel):
    amount: float = Field(gt=0, le=100000, allow_inf_nan=False, strict=True)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class RecommendationValue(DomainModel):
    place_id: UUID
    category: Literal["dining", "activity"]


class TrustValue(DomainModel):
    person_id: UUID
    category: Literal["dining", "activity"]


VALUE_TYPES = {
    "dietary": TextValue,
    "cuisine": TextValue,
    "budget": BudgetValue,
    "activity": TextValue,
    "pace": TextValue,
    "flight_seat": TextValue,
    "private_note": TextValue,
    "recommendation": RecommendationValue,
    "trust": TrustValue,
}
TASK_KINDS = {
    "dining": {"dietary", "cuisine", "budget", "recommendation", "trust"},
    "activity": {"activity", "pace", "recommendation", "trust"},
    "itinerary": {"dietary", "cuisine", "budget", "activity", "pace", "recommendation", "trust"},
    "flight": {"flight_seat"},
}


class ContextProvenance(DomainModel):
    source_type: Literal["user_explicit", "derived", "recommendation", "legacy_preference"]
    source_id: str = Field(min_length=1, max_length=300)
    source_person_id: UUID | None = None
    source_space_id: UUID | None = None


class ContextFact(TenantScopedRecord):
    owner_person_id: UUID
    subject_id: UUID
    kind: FactKind
    value: dict
    strength: Literal["hard", "strong", "weak"] = "weak"
    confidence: float | None = Field(default=None, ge=0, le=1)
    space_id: UUID | None = None
    visibility: Literal["private", "space", "explicit", "derived"] = "private"
    provenance: ContextProvenance

    @model_validator(mode="after")
    def validate_payload(self):
        VALUE_TYPES[self.kind].model_validate(self.value)
        if self.visibility in {"space", "derived"} and self.space_id is None:
            raise ValueError("shared and derived facts require an explicit space")
        if self.kind == "dietary" and self.strength != "hard":
            raise ValueError("dietary restrictions must be hard constraints")
        return self


class ContextMembership(DomainModel):
    tenant_id: UUID
    space_id: UUID
    person_id: UUID
    role: Literal["owner", "member", "viewer"]
    status: Literal["invited", "active", "removed"]


class ContextGrant(DomainModel):
    tenant_id: UUID
    fact_id: UUID
    space_id: UUID
    allow_use: bool = False
    allow_disclosure: bool = False
    active: bool = True


class CompileContextRequest(DomainModel):
    tenant_id: UUID
    actor_id: UUID
    shared_space_id: UUID
    task: ContextTask
    participant_ids: list[UUID] | None = None
    include_actor_private: bool = False


class PreferenceConflict(DomainModel):
    kind: FactKind
    fact_ids: list[UUID]
    participant_ids: list[UUID]


class CompiledContext(DomainModel):
    version: str = "context-v1"
    participant_ids: list[UUID]
    hard_constraints: list[ContextFact] = Field(default_factory=list)
    soft_preferences: list[ContextFact] = Field(default_factory=list)
    relevant_facts: list[ContextFact] = Field(default_factory=list)
    social_signals: list[ContextFact] = Field(default_factory=list)
    conflicts: list[PreferenceConflict] = Field(default_factory=list)
    consensus: list[FactKind] = Field(default_factory=list)
    unknown_participant_ids: list[UUID] = Field(default_factory=list)
    provenance: list[ContextProvenance] = Field(default_factory=list)
    disclosure_metadata: dict[str, str] = Field(default_factory=dict)


class GroupPreferenceResolver:
    """Preserve individuals; report simple competing strong choices, never average."""

    @staticmethod
    def resolve(facts: list[ContextFact], participants: list[UUID]):
        conflicts, consensus = [], []
        for kind in ("cuisine", "activity", "pace"):
            rows = [f for f in facts if f.kind == kind]
            strong = [f for f in rows if f.strength in {"hard", "strong"}]
            if (
                len({f.subject_id for f in strong}) > 1
                and len({str(f.value).casefold() for f in strong}) > 1
            ):
                conflicts.append(
                    PreferenceConflict(
                        kind=kind,
                        fact_ids=[f.id for f in strong],
                        participant_ids=sorted({f.subject_id for f in strong}, key=str),
                    )
                )
            if participants and all(any(f.subject_id == p for f in rows) for p in participants):
                values = [
                    {str(f.value).casefold() for f in rows if f.subject_id == p}
                    for p in participants
                ]
                if set.intersection(*values):
                    consensus.append(kind)
        return conflicts, consensus


class ContextCompiler:
    """Compile only context safe to expose to the requested space audience.

    Use-only grants cannot leak their source facts: owners must separately publish a
    validated derived constraint. No automatic inference declassifies private text.
    """

    def compile(
        self,
        request: CompileContextRequest,
        *,
        memberships: list[ContextMembership],
        facts: list[ContextFact],
        grants: list[ContextGrant] = (),
    ) -> CompiledContext:
        active = [
            m
            for m in memberships
            if m.tenant_id == request.tenant_id
            and m.space_id == request.shared_space_id
            and m.status == "active"
        ]
        if not any(m.person_id == request.actor_id and m.role != "viewer" for m in active):
            raise PermissionError("context compilation requires an active participant")
        eligible = {m.person_id for m in active if m.role != "viewer"}
        participants = sorted(
            eligible if request.participant_ids is None else set(request.participant_ids), key=str
        )
        if not participants or not set(participants) <= eligible:
            raise PermissionError("participants must be active space participants")
        solo_private = len(active) == 1 and participants == [request.actor_id]
        allowed_grants = {
            g.fact_id
            for g in grants
            if g.active
            and g.allow_use
            and g.allow_disclosure
            and g.tenant_id == request.tenant_id
            and g.space_id == request.shared_space_id
        }
        selected = []
        for fact in sorted(facts, key=lambda f: str(f.id)):
            if fact.tenant_id != request.tenant_id or fact.space_id not in {
                None,
                request.shared_space_id,
            }:
                continue
            if fact.kind not in TASK_KINDS[request.task]:
                continue
            if (
                fact.kind in {"recommendation", "trust"}
                and request.task != "itinerary"
                and fact.value["category"] != request.task
            ):
                continue
            if fact.subject_id not in participants and fact.kind != "recommendation":
                continue
            shared = (
                fact.visibility in {"space", "derived"} and fact.space_id == request.shared_space_id
            )
            private = solo_private and fact.owner_person_id == request.actor_id
            actor_private = (
                request.include_actor_private
                and fact.visibility == "private"
                and fact.space_id is None
                and fact.owner_person_id == request.actor_id
                and fact.subject_id == request.actor_id
            )
            if not (shared or private or actor_private or fact.id in allowed_grants):
                continue
            selected.append(fact)
        conflicts, consensus = GroupPreferenceResolver.resolve(selected, participants)
        return CompiledContext(
            participant_ids=participants,
            relevant_facts=selected,
            hard_constraints=[f for f in selected if f.strength == "hard"],
            soft_preferences=[f for f in selected if f.strength != "hard"],
            social_signals=[f for f in selected if f.kind in {"recommendation", "trust"}],
            conflicts=conflicts,
            consensus=consensus,
            unknown_participant_ids=[
                p for p in participants if not any(f.subject_id == p for f in selected)
            ],
            provenance=[f.provenance for f in selected],
            disclosure_metadata={
                str(f.id): "actor_only"
                if f.visibility == "private" and f.id not in allowed_grants
                else "space"
                for f in selected
            },
        )
