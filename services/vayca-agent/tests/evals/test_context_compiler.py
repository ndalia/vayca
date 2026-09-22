"""Synthetic, model-free compiler acceptance scenarios and trust-boundary checks."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from vayca_agent.domain.context import (
    CompileContextRequest,
    ContextCompiler,
    ContextFact,
    ContextGrant,
    ContextMembership,
    ContextProvenance,
)
from vayca_agent.services.shared_context import (
    personalization_person_ids,
    project_trip_personalization,
)

TENANT, SPACE, NEHA, MAYA, SAM, SARAH = [UUID(int=i) for i in range(1, 7)]


def fact(person, kind, value, *, number=10, visibility="space", strength="weak", **kwargs):
    return ContextFact(
        id=UUID(int=number),
        tenant_id=TENANT,
        owner_person_id=person,
        subject_id=person,
        space_id=SPACE if visibility != "private" else None,
        kind=kind,
        value=value,
        strength=strength,
        visibility=visibility,
        provenance=ContextProvenance(
            source_type="user_explicit", source_id=f"source:{number}", source_person_id=person
        ),
        **kwargs,
    )


def compile(
    facts,
    *,
    task="dining",
    participants=(NEHA, MAYA),
    grants=(),
    actor=NEHA,
    include_actor_private=False,
):
    return ContextCompiler().compile(
        CompileContextRequest(
            tenant_id=TENANT,
            actor_id=actor,
            shared_space_id=SPACE,
            task=task,
            include_actor_private=include_actor_private,
        ),
        memberships=[
            ContextMembership(
                tenant_id=TENANT,
                space_id=SPACE,
                person_id=p,
                role="owner" if p == NEHA else "member",
                status="active",
            )
            for p in participants
        ],
        facts=facts,
        grants=list(grants),
    )


def test_dietary_constraint_preserved_not_averaged():
    diet = fact(NEHA, "dietary", {"text": "vegetarian"}, strength="hard")
    sushi = fact(MAYA, "cuisine", {"text": "sushi"}, number=11, strength="strong")
    result = compile([diet, sushi])
    assert result.hard_constraints == [diet]
    assert result.soft_preferences == [sushi]
    assert result.provenance == [diet.provenance, sushi.provenance]


def test_private_reason_never_leaks_through_use_only_grant():
    private = fact(SAM, "private_note", {"text": "financial stress"}, visibility="private")
    budget = fact(
        SAM,
        "budget",
        {"amount": 50, "currency": "USD"},
        number=11,
        visibility="derived",
        strength="hard",
    )
    result = compile(
        [private, budget],
        participants=(NEHA, SAM),
        grants=[
            ContextGrant(
                tenant_id=TENANT,
                space_id=SPACE,
                fact_id=private.id,
                allow_use=True,
            )
        ],
    )
    assert result.hard_constraints == [budget]
    assert "financial stress" not in result.model_dump_json()
    assert private.provenance.source_id not in result.model_dump_json()


def test_group_projection_includes_only_authenticated_actor_private_facts():
    neha_private = fact(
        NEHA,
        "cuisine",
        {"text": "Japanese food"},
        visibility="private",
        number=12,
    )
    maya_private = fact(
        MAYA,
        "cuisine",
        {"text": "Mexican food"},
        visibility="private",
        number=13,
    )

    neha_context = compile(
        [neha_private, maya_private],
        include_actor_private=True,
    )
    maya_context = compile(
        [neha_private, maya_private],
        actor=MAYA,
        include_actor_private=True,
    )

    assert neha_context.relevant_facts == [neha_private]
    assert maya_context.relevant_facts == [maya_private]
    assert project_trip_personalization(neha_context)["preferences"] == [
        {
            "kind": "cuisine",
            "strength": "weak",
            "confidence": None,
            "text": "Japanese food",
        }
    ]
    assert project_trip_personalization(maya_context)["preferences"][0]["text"] == ("Mexican food")


def test_strong_activity_conflict_is_not_consensus():
    result = compile(
        [
            fact(NEHA, "activity", {"text": "art museum"}, strength="strong"),
            fact(MAYA, "activity", {"text": "outdoor activity"}, number=11, strength="strong"),
        ],
        task="activity",
    )
    assert len(result.conflicts) == 1
    assert result.conflicts[0].participant_ids == [NEHA, MAYA]
    assert result.consensus == []


def test_social_recommendation_keeps_who_trusts_whom_and_place():
    trust = fact(MAYA, "trust", {"person_id": str(SARAH), "category": "dining"}, strength="strong")
    recommendation = fact(
        SARAH, "recommendation", {"place_id": str(UUID(int=99)), "category": "dining"}, number=11
    )
    result = compile([trust, recommendation])
    assert result.social_signals == [trust, recommendation]
    assert result.provenance[1].source_person_id == SARAH


def test_personalization_projection_keeps_safe_social_attribution():
    trust = fact(MAYA, "trust", {"person_id": str(SARAH), "category": "dining"}, strength="strong")
    recommendation = fact(
        SARAH,
        "recommendation",
        {"place_id": str(UUID(int=99)), "category": "dining"},
        number=11,
    )
    result = compile([trust, recommendation])

    assert personalization_person_ids(result) == {MAYA, SARAH}
    projected = project_trip_personalization(
        result,
        person_labels={MAYA: "Maya", SARAH: "Sarah"},
    )

    assert projected["social"] == [
        {
            "type": "trust",
            "category": "dining",
            "from": "Maya",
            "trusted_person": "Sarah",
        },
        {
            "type": "recommendation",
            "place_id": str(UUID(int=99)),
            "category": "dining",
            "recommended_by": "Sarah",
        },
    ]
    assert "source:10" not in str(projected)


def test_irrelevant_flight_memory_is_not_retrieved_for_ice_cream():
    seat = fact(NEHA, "flight_seat", {"text": "window"}, visibility="private")
    cuisine = fact(NEHA, "cuisine", {"text": "ice cream"}, number=11, visibility="private")
    result = compile([seat, cuisine], participants=(NEHA,))
    assert result.relevant_facts == [cuisine]
    assert result.disclosure_metadata[str(cuisine.id)] == "actor_only"


def test_selection_cannot_hide_other_members_to_declassify_private_fact():
    private = fact(NEHA, "budget", {"amount": 50, "currency": "USD"}, visibility="private")
    request = CompileContextRequest(
        tenant_id=TENANT,
        actor_id=NEHA,
        shared_space_id=SPACE,
        task="dining",
        participant_ids=[NEHA],
    )
    members = [
        ContextMembership(
            tenant_id=TENANT, space_id=SPACE, person_id=p, role="member", status="active"
        )
        for p in (NEHA, MAYA)
    ]
    result = ContextCompiler().compile(request, memberships=members, facts=[private])
    assert result.relevant_facts == []
    assert (
        compile(
            [private],
            grants=[
                ContextGrant(tenant_id=TENANT, space_id=SPACE, fact_id=private.id, allow_use=True)
            ],
        ).relevant_facts
        == []
    )


def test_explicit_grant_requires_disclosure_and_matching_tenant():
    private = fact(NEHA, "cuisine", {"text": "Japanese"}, visibility="private")
    grant = ContextGrant(
        tenant_id=TENANT, space_id=SPACE, fact_id=private.id, allow_use=True, allow_disclosure=True
    )
    assert compile([private], grants=[grant]).relevant_facts == [private]
    grant.tenant_id = UUID(int=999)
    assert compile([private], grants=[grant]).relevant_facts == []


def test_removed_actor_or_nonmember_participant_cannot_compile():
    request = CompileContextRequest(
        tenant_id=TENANT, actor_id=NEHA, shared_space_id=SPACE, task="dining"
    )
    member = ContextMembership(
        tenant_id=TENANT, space_id=SPACE, person_id=NEHA, role="owner", status="removed"
    )
    with pytest.raises(PermissionError):
        ContextCompiler().compile(request, memberships=[member], facts=[])
    member.status = "active"
    request.participant_ids = [SARAH]
    with pytest.raises(PermissionError):
        ContextCompiler().compile(request, memberships=[member], facts=[])


def test_schema_less_or_malformed_facts_fail_closed():
    with pytest.raises(ValidationError):
        fact(NEHA, "budget", {"amount": "a little", "currency": "USD"})
    with pytest.raises(ValidationError):
        fact(NEHA, "budget", {"amount": 50, "currency": "USD", "reason": "secret"})
    with pytest.raises(ValidationError):
        fact(NEHA, "dietary", {"text": "vegetarian"})


def test_itinerary_viewer_is_not_implicitly_granted_context_compilation():
    request = CompileContextRequest(
        tenant_id=TENANT, actor_id=MAYA, shared_space_id=SPACE, task="dining"
    )
    members = [
        ContextMembership(
            tenant_id=TENANT, space_id=SPACE, person_id=NEHA, role="owner", status="active"
        ),
        ContextMembership(
            tenant_id=TENANT, space_id=SPACE, person_id=MAYA, role="viewer", status="active"
        ),
    ]
    with pytest.raises(PermissionError):
        ContextCompiler().compile(request, memberships=members, facts=[])


def test_context_metrics_have_explicit_denominators():
    """Small acceptance counts, not a claim of statistical production accuracy."""
    diet = fact(NEHA, "dietary", {"text": "vegetarian"}, strength="hard")
    seat = fact(NEHA, "flight_seat", {"text": "window"}, number=11)
    result = compile([diet, seat])
    metrics = {
        "relevant_context_precision": len({diet.id} & {f.id for f in result.relevant_facts})
        / len(result.relevant_facts),
        "hard_constraint_preservation": len(result.hard_constraints) / 1,
        "private_information_leakage": sum(
            f.visibility == "private" for f in result.relevant_facts
        ),
        "provenance_preservation": len(result.provenance) / len(result.relevant_facts),
    }
    assert metrics == {
        "relevant_context_precision": 1,
        "hard_constraint_preservation": 1,
        "private_information_leakage": 0,
        "provenance_preservation": 1,
    }
