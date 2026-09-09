"""Small, serializable schemas used at the research boundaries."""

from typing import Any, Literal

from pydantic import BaseModel, Field


class Person(BaseModel):
    person_id: str


class Item(BaseModel):
    item_id: str
    domain_id: str


class Domain(BaseModel):
    domain_id: str
    label: str


class Interaction(BaseModel):
    event_id: str
    user_id: str
    item_id: str
    domain_id: str
    rating: float
    helpfulness: float | None = None
    timestamp: int | None = None


class ExplicitRelationship(BaseModel):
    relationship_id: str
    source_user_id: str
    target_user_id: str
    relation_type: str = "explicit_trust"
    time_bucket: str | None = None


class DerivedRelationship(BaseModel):
    relationship_id: str
    source_user_id: str
    target_user_id: str
    relation_type: str = "behavioral_affinity"
    domain_id: str
    weight: float
    confidence: float
    support_count: int
    evidence_ids: list[str] = Field(default_factory=list)
    provenance: Literal["derived"] = "derived"
    derivation_method: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class SocialContextEdge(BaseModel):
    relationship_id: str
    source_user_id: str
    target_user_id: str
    relation_type: str
    domain_id: str | None = None
    weight: float | None = None
    confidence: float | None = None
    support_count: int | None = None
    valid_from: int | None = None
    valid_to: int | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    provenance: Literal["observed", "derived"]
    derivation_method: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Evidence(BaseModel):
    evidence_id: str
    event_id: str
    description: str | None = None
    timestamp: int | None = None
    provenance: Literal["observed", "derived"] = "observed"


class EgoWorld(BaseModel):
    world_id: str
    focal_user_id: str
    people: list[Person]
    relationships: list[SocialContextEdge]
    items: list[Item]
    interactions: list[Interaction]
    domains: list[Domain]
    time_range: tuple[int | None, int | None]
    pseudonyms: dict[str, str]
    item_names: dict[str, str]
    metadata: dict[str, Any] = Field(default_factory=dict)


class BenchmarkQuestion(BaseModel):
    question_id: str
    world_id: str
    question_type: Literal["domain_affinity", "cross_domain", "abstention"]
    query_time: int | None
    question: str
    candidate_answers: list[str]
    answer: str
    target_domain: str
    evidence_event_ids: list[str] = Field(default_factory=list)
    relationship_ids: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExperimentResult(BaseModel):
    experiment_id: str
    question_id: str
    architecture: str
    answer: str | None = None
    score: float | None = None
    latency_ms: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
