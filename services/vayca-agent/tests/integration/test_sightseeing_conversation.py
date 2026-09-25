"""Questionnaire to persisted day draft through the real inbox and private editor."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from tests.integration.test_channel_linking import envelope, setup
from tests.integration.test_conversation_intent import IntentProvider
from tests.integration.test_inbox import runtime_for
from tests.integration.test_postgres_persistence import engine, pytestmark  # noqa: F401

from vayca_agent.api.itinerary import get_agenda
from vayca_agent.db.models import AuditLog, Conversation, OutboundDelivery, TripItem
from vayca_agent.db.session import UnitOfWork
from vayca_agent.recommendation import Place, StaticPlaceProvider
from vayca_agent.services.coordinator import ApplicationCoordinator
from vayca_agent.services.inbox import process, receive
from vayca_agent.services.modeling import ModelRouter, ModelTier
from vayca_agent.services.plan_conversation import plan_reply
from vayca_agent.services.plans import (
    PlanInput,
    PlanUndo,
    agenda,
    issue_grant,
    save_plan,
    undo_plans,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["existing_10", "existing_7", "new_7", "semantic_7", "grounding_7"]
)
async def test_questions_precede_search_and_full_draft_survives_new_link(engine, scenario):  # noqa: F811
    day_count = 10 if scenario == "existing_10" else 7
    expected_stops = day_count * 5
    factory, tenant, _, owner, peer = await setup(engine)
    runtime = runtime_for(factory, [])
    classifier = IntentProvider()
    runtime.coordinator.model_router = ModelRouter({ModelTier.FAST: classifier})
    runtime.coordinator.itinerary_base_url = "https://example.com"
    runtime.coordinator.google_maps_embed_api_key = "embed-only-test-key"
    runtime.coordinator.recommendation_backend = (
        "google_grounding" if scenario == "grounding_7" else "google_places"
    )
    runtime.coordinator.place_provider = StaticPlaceProvider(
        [
            Place(
                id=f"place-{i}",
                provider="google_grounding" if scenario == "grounding_7" else "google_places",
                provider_id=f"place-{i}",
                entity_type="activity",
                name=f"Attraction {i}",
                address=f"{i} Example Street, Paris, France",
                categories=["tourist_attraction"],
                website=f"https://example.com/place/{i}",
                rating=None if scenario == "grounding_7" else 4.8,
                review_count=None if scenario == "grounding_7" else 10000,
                latitude=48.85 + (i % 10) * 0.001,
                longitude=2.3 + (i // 10) * 0.001,
                metadata={
                    "verification_level": "discovery" if scenario == "grounding_7" else "checked",
                    "business_status": "OPERATIONAL",
                    "existence_confidence": 0.95,
                    "discovery_lane": "famous" if i < 40 else "local",
                },
            )
            for i in range(80)
        ]
    )
    provider = runtime.coordinator.place_provider
    provider.search = AsyncMock(wraps=provider.search)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await runtime.coordinator.persist_message(
        source, thread_id=source.external_thread_id
    )
    if scenario != "new_7":
        async with UnitOfWork(factory) as uow:
            trip = await uow.repo.create_trip(
                tenant,
                owner_user_id=owner,
                name="Paris",
                destination="Paris",
                starts_on=date(2026, 10, 1),
                ends_on=date(2026, 10, day_count),
                timezone="Europe/Paris",
            )
            row = await uow.session.get(Conversation, message.conversation_id)
            row.metadata_json = {
                "active_trip_id": str(trip.id),
                "trip_interests": {str(trip.id): {"text": "Culture"}},
                "pending_trip_creation": {"destination": "", "awaiting": "destination"}
                if scenario == "existing_7"
                else None,
            }

    async def send(text, click=None):
        incoming = envelope(tenant, text).model_copy(
            update={"user_id": owner, "metadata": {"interactive_reply_id": click} if click else {}}
        )
        job = await receive(
            runtime.coordinator,
            incoming,
            "whatsapp",
            incoming.external_message_id,
            {},
            incoming.external_thread_id,
        )
        assert await process(runtime, tenant, UUID(job["work_id"])) == "completed"
        async with factory() as session:
            row = await session.scalar(
                select(OutboundDelivery).order_by(OutboundDelivery.created_at.desc()).limit(1)
            )
            return row.message

    if scenario == "new_7":
        destination_prompt = await send("Plan my trip")
        assert "Where are you going" in destination_prompt["text"]
        date_prompt = await send("Paris")
        assert "start and end dates" in date_prompt["text"]
        first = await send("October 1-7, 2026")
        assert "Created your Paris trip" in first["text"]
        assert "whole day-by-day itinerary" in first["text"]
        assert "Want a trip photo card? Send one photo here within 24 hours." in first["text"]
        assert "I’ll use only the photo you choose;" in first["text"]
        assert "Europe/Paris" not in first["text"]
        async with UnitOfWork(factory) as uow:
            row = await uow.session.get(Conversation, message.conversation_id)
            trip = await uow.repo.get_trip(tenant, UUID(row.metadata_json["active_trip_id"]))
    else:
        first = await send(
            "Could you sort out every day of that week for us?"
            if scenario == "semantic_7"
            else "Give me a whole itinerary for Paris"
            if scenario == "existing_10"
            else "Plan my trip"
        )
        assert f"whole {day_count}-day" in first["text"]
    assert "balance" in first["text"]
    buttons = first["metadata"]["whatsapp_choices"]
    second = await send("50/50 mix", buttons[1]["id"])
    assert "activities per day" in second["text"]
    stale = await send("80% famous", buttons[0]["id"])
    assert "expired" in stale["text"]
    third = await send("5 · Packed", second["metadata"]["whatsapp_choices"][2]["id"])
    assert "enjoy most" in third["text"]
    invalid = await send("I don't like museums")
    assert "enjoy most" in invalid["text"]  # A dislike must not become a positive preference.
    food = await send("Nature & views", third["metadata"]["whatsapp_choices"][2]["id"])
    assert "food" in food["text"]
    transport = await send("Skip meal stops", food["metadata"]["whatsapp_choices"][2]["id"])
    assert "Métro" in transport["text"]
    must_see = await send("Walking", transport["metadata"]["whatsapp_choices"][0]["id"])
    assert "Eiffel Tower" in must_see["text"]
    style = await send("No must-sees", must_see["metadata"]["whatsapp_choices"][0]["id"])
    assert "good day" in style["text"]
    walking = await send("Markets, quiet cafes, and time to wander")
    assert "walkable cluster" in walking["text"]
    max_walk = await send("One walkable cluster", walking["metadata"]["whatsapp_choices"][0]["id"])
    assert "walking" in max_walk["text"]
    metro = await send("Up to 20 minutes", max_walk["metadata"]["whatsapp_choices"][1]["id"])
    assert "metro" in metro["text"].casefold()
    neighborhood = await send("For longer gaps", metro["metadata"]["whatsapp_choices"][0]["id"])
    assert "neighborhood" in neighborhood["text"]
    shopping = await send(
        "One neighborhood at a time", neighborhood["metadata"]["whatsapp_choices"][0]["id"]
    )
    assert "shopping" in shopping["text"].casefold()
    confirmation = await send(
        "No shopping planned", shopping["metadata"]["whatsapp_choices"][0]["id"]
    )
    confirmation = await send("Keep it here", confirmation["metadata"]["whatsapp_choices"][0]["id"])
    assert "Here's what I heard" in confirmation["text"]
    assert "Markets, quiet cafes, and time to wander" in confirmation["text"]
    assert "walking" in confirmation["text"]
    provider.search.assert_not_awaited()
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        assert not row.metadata_json.get("itinerary_drafts")
    if scenario in {"existing_10", "existing_7"}:
        changing = scenario == "existing_10"
        restart = await send(
            "Change answers" if changing else "Pause",
            confirmation["metadata"]["whatsapp_choices"][1 if changing else 2]["id"],
        )
        if not changing:
            assert "paused" in restart["text"]
            restart = await send("Plan my trip")
        assert "balance" in restart["text"]
        for answer in (
            "50/50",
            "packed",
            "outdoors",
            "skip",
            "walking",
            "none",
            "surprise me",
            "One walkable cluster",
            "Up to 20 minutes",
            "For longer gaps",
            "One neighborhood at a time",
            "No shopping planned",
            "Keep it here",
        ):
            confirmation = await send(answer)
        assert "Here's what I heard" in confirmation["text"]
        provider.search.assert_not_awaited()
    # Stale buttons and unrelated replies cannot approve the summarized preferences.
    stale = await send("Walking", transport["metadata"]["whatsapp_choices"][0]["id"])
    assert "expired" in stale["text"]
    repeated = await send("maybe")
    assert "Here's what I heard" in repeated["text"]
    provider.search.assert_not_awaited()
    result = await send("Build my draft", confirmation["metadata"]["whatsapp_choices"][0]["id"])
    assert provider.search.await_count == 1
    assert f"{expected_stops} of {expected_stops}" in result["text"]
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        assert row.metadata_json["itinerary_question"] is None
        draft = row.metadata_json["itinerary_drafts"][str(trip.id)]
        assert row.metadata_json["sightseeing_preferences"][str(trip.id)]["interests"] == [
            "outdoors"
        ]
        assert draft["itinerary"]["preferences"]["interests"] == ["outdoors"]
        assert draft["itinerary"]["planned_count"] == expected_stops
        if scenario == "grounding_7":
            assert all(option["verification_level"] == "discovery" for option in draft["options"])
        assert len(draft["itinerary"]["days"]) == day_count
        assert len(await uow.repo.list_trips(tenant, owner_user_id=owner)) == 1
        assert not list(await uow.session.scalars(select(TripItem)))
        # Expiring transient recommendations leaves the owned draft reachable by a new link.
        row.metadata_json = {**row.metadata_json, "recommendation_options": None}
        token = await issue_grant(uow.repo, source, trip.id)
    response = await get_agenda((runtime.coordinator, (tenant, owner, trip.id), token))
    import json

    assert (
        json.loads(response.body)["recommendations"]["itinerary"]["planned_count"] == expected_stops
    )
    assert json.loads(response.body)["maps_embed_key"] == "embed-only-test-key"
    assert "frame-src https://www.google.com" in response.headers["content-security-policy"]
    for day in json.loads(response.body)["recommendations"]["itinerary"]["days"]:
        assert len(day["schedule"]) == 5
        assert [stop["option_index"] for stop in day["schedule"]] == day["option_indices"]
        assert all(stop["ends_local"] <= day["date"] + "T18:00" for stop in day["schedule"])
        assert day["warnings"]  # Missing hours remain explicit after persistence and reload.
    async with UnitOfWork(factory) as uow:
        await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanInput(
                title="Long lunch with friends",
                kind="dining",
                status="booked",
                starts_local="2026-10-01T11:30",
                duration_minutes=180,
                timezone="Europe/Paris",
            ),
        )
    refreshed = await get_agenda((runtime.coordinator, (tenant, owner, trip.id), token))
    # Reading a reviewed draft must not silently regenerate it around a new booking.
    frozen = json.loads(response.body)["recommendations"]
    refreshed_view = json.loads(refreshed.body)
    assert refreshed_view["recommendations"] == frozen
    assert any(item["title"] == "Long lunch with friends" for item in refreshed_view["items"])
    from fastapi import HTTPException

    from vayca_agent.api.itinerary import approve_day, recommendations
    from vayca_agent.services.itinerary_drafts import DraftDayApproval
    from vayca_agent.services.recommendations import RecommendationRequest

    with pytest.raises(HTTPException) as conflicted:
        await approve_day(
            UUID(frozen["draft_id"]),
            date(2026, 10, 1),
            DraftDayApproval(draft_version=frozen["version"], request_id=uuid4()),
            (runtime.coordinator, (tenant, owner, trip.id), token),
        )
    assert conflicted.value.status_code == 409

    with pytest.raises(HTTPException) as web_planning:
        await recommendations(
            RecommendationRequest(query="Plan my trip"),
            (runtime.coordinator, (tenant, owner, trip.id), token),
        )
    assert web_planning.value.status_code == 409
    assert "WhatsApp" in web_planning.value.detail
    assert provider.search.await_count == 1
    next_request = await send("More recommendations for Paris")
    assert "balance" in next_request["text"]  # Stored tastes never bypass confirmation.
    assert len(classifier.calls) == (1 if scenario == "semantic_7" else 0)


@pytest.mark.asyncio
async def test_editor_substitution_persists_and_rejects_stale_or_unfitting_choices(engine):  # noqa: F811
    import json

    from fastapi import HTTPException

    from vayca_agent.api.itinerary import DraftSubstitution, substitute
    from vayca_agent.recommendation.models import SightseeingPreferences
    from vayca_agent.services.sightseeing import build_day_draft

    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await runtime.coordinator.persist_message(
        source, thread_id=source.external_thread_id
    )
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Paris",
            destination="Paris",
            starts_on=date(2026, 10, 1),
            ends_on=date(2026, 10, 1),
            timezone="Europe/Paris",
        )
        options = [
            {
                "title": f"Stop {i}",
                "location": "Paris, France",
                "source_url": f"https://example.com/{i}",
                "kind": "activity",
                "latitude": 48.85 + i * 0.001,
                "longitude": 2.3,
                "discovery_lane": "local",
            }
            for i in range(4)
        ]
        options[3]["regular_opening_hours"] = {"periods": []}
        draft = {
            "options": options,
            "itinerary": build_day_draft(
                options,
                {
                    "trip": {
                        "starts_on": "2026-10-01",
                        "ends_on": "2026-10-01",
                        "timezone": "Europe/Paris",
                    },
                    "items": [],
                },
                SightseeingPreferences(famous_share=0, stops_per_day=2),
            ),
        }
        row = await uow.session.get(Conversation, message.conversation_id)
        row.metadata_json = {
            "itinerary_drafts": {str(trip.id): draft, "another-trip": {"keep": True}}
        }
        token = await issue_grant(uow.repo, source, trip.id)
    auth = (runtime.coordinator, (tenant, owner, trip.id), token)
    for replacement in (1, 3, 99):
        with pytest.raises(HTTPException) as failure:
            await substitute(
                DraftSubstitution(
                    source_url=options[0]["source_url"],
                    replacement_url=f"https://example.com/{replacement}",
                ),
                auth,
            )
        assert failure.value.status_code == 422
    response = await substitute(
        DraftSubstitution(
            source_url=options[0]["source_url"], replacement_url=options[2]["source_url"]
        ),
        auth,
    )
    result = json.loads(response.body)
    assert result["itinerary"]["planned_count"] == 2
    assert result["options"][0]["title"] == "Stop 2"
    assert not any(option["title"] == "Stop 0" for option in result["options"])
    with pytest.raises(HTTPException) as failure:
        await substitute(
            DraftSubstitution(
                source_url=options[0]["source_url"], replacement_url=options[2]["source_url"]
            ),
            auth,
        )
    assert failure.value.status_code == 422
    refreshed = json.loads((await get_agenda(auth)).body)["recommendations"]
    assert refreshed["options"] == result["options"]
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        assert row.metadata_json["itinerary_drafts"]["another-trip"] == {"keep": True}
        assert not list(await uow.session.scalars(select(TripItem)))
    rejected = json.loads(
        (await substitute(DraftSubstitution(source_url=options[2]["source_url"]), auth)).body
    )
    assert not any(
        option["source_url"] == options[2]["source_url"] for option in rejected["options"]
    )
    reloaded = json.loads((await get_agenda(auth)).body)["recommendations"]
    assert reloaded["options"] == rejected["options"]
    async with UnitOfWork(factory) as uow:
        await issue_grant(uow.repo, source, trip.id)
    assert json.loads((await get_agenda(auth)).body)["recommendations"] == reloaded
    async with UnitOfWork(factory) as uow:
        from vayca_agent.db.models import TripAccessSession
        from vayca_agent.services.social import resolve_access_session

        access = await resolve_access_session(uow.repo, auth[2])
        session = await uow.session.get(TripAccessSession, access["session_id"])
        session.revoked_at = datetime.now(UTC)
    with pytest.raises(HTTPException) as failure:
        await substitute(
            DraftSubstitution(
                source_url=options[1]["source_url"], replacement_url=options[3]["source_url"]
            ),
            auth,
        )
    assert failure.value.status_code == 401


@pytest.mark.asyncio
async def test_named_destination_switches_away_from_pending_other_trip(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory, itinerary_base_url="https://example.com")
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await coordinator.persist_message(source, thread_id=source.external_thread_id)
    async with UnitOfWork(factory) as uow:
        mumbai = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Mumbai",
            destination="Mumbai",
            starts_on=date(2026, 11, 1),
            ends_on=date(2026, 11, 5),
            timezone="Asia/Kolkata",
        )
        paris = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Paris",
            destination="Paris",
            starts_on=date(2026, 12, 1),
            ends_on=date(2026, 12, 5),
            timezone="Europe/Paris",
        )
        row = await uow.session.get(Conversation, message.conversation_id)
        row.metadata_json = {
            "active_trip_id": str(mumbai.id),
            "itinerary_question": {
                "trip_id": str(mumbai.id),
                "query": "Plan my trip",
                "destination": "Mumbai",
                "answers": {},
                "token": "pending-mumbai",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        }
        uow.session.add(
            OutboundDelivery(
                id=UUID("00000000-0000-0000-0000-000000000778"),
                tenant_id=tenant,
                user_id=owner,
                provider="whatsapp",
                dedupe_key="pending-mumbai-question",
                message={"thread_id": source.external_thread_id, "text": "Where are you going?"},
                status="accepted",
                attempts=1,
                available_at=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
                external_message_id="pending-mumbai-question",
            )
        )

    reply = await plan_reply(
        coordinator,
        source.model_copy(
            update={
                "external_message_id": "paris-switch",
                "external_thread_id": "new-chat",
                "envelope_id": UUID("00000000-0000-0000-0000-000000000779"),
                "metadata": {"reply_to_id": "pending-mumbai-question"},
                "text": "What about a Paris itinerary?",
            }
        ),
    )
    assert "Paris" in reply
    assert "Mumbai" not in reply
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        assert row.metadata_json["active_trip_id"] == str(paris.id)
        assert row.metadata_json["itinerary_question"] is None
        assert (
            row.metadata_json["shelved_workloads"][str(mumbai.id)]["state"]["itinerary_question"][
                "token"
            ]
            == "pending-mumbai"
        )


@pytest.mark.asyncio
async def test_new_destination_plan_does_not_reuse_active_amsterdam(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory, itinerary_base_url="https://example.com")
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await coordinator.persist_message(source, thread_id=source.external_thread_id)
    async with UnitOfWork(factory) as uow:
        amsterdam = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Amsterdam",
            destination="Amsterdam",
            starts_on=date(2026, 11, 1),
            ends_on=date(2026, 11, 5),
            timezone="Europe/Amsterdam",
        )
        row = await uow.session.get(Conversation, message.conversation_id)
        row.metadata_json = {"active_trip_id": str(amsterdam.id)}

    first = await plan_reply(
        coordinator,
        source.model_copy(update={"envelope_id": uuid4(), "text": "Plan my trip to Greece"}),
    )
    assert "Greece" in first
    assert "What start and end dates" in first
    assert "Amsterdam is on hold" in first

    duration = await plan_reply(
        coordinator,
        source.model_copy(update={"envelope_id": uuid4(), "text": "7 days"}),
    )
    assert "I'll plan 7 days" in duration
    assert "start date" in duration

    created = await plan_reply(
        coordinator,
        source.model_copy(update={"envelope_id": uuid4(), "text": "October 1"}),
    )
    assert "Created your Greece trip" in created
    assert "Planning for Greece" in created
    assert "Greece covers multiple places" in created
    assert "Athens" in created
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        greece = await uow.repo.get_trip(tenant, UUID(row.metadata_json["active_trip_id"]))
        assert greece.destination == "Greece"
        assert greece.timezone == "Europe/Athens"
        assert row.metadata_json["shelved_workloads"][str(amsterdam.id)]["label"] == "Amsterdam"


@pytest.mark.asyncio
async def test_shelved_workloads_switch_to_greece_and_resume_amsterdam(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory, itinerary_base_url="https://example.com")
    coordinator.recommendation_backend = "google_places"
    provider = StaticPlaceProvider([])
    provider.search = AsyncMock(wraps=provider.search)
    coordinator.place_provider = provider
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await coordinator.persist_message(source, thread_id=source.external_thread_id)
    async with UnitOfWork(factory) as uow:
        amsterdam = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Amsterdam",
            destination="Amsterdam",
            starts_on=date(2026, 11, 1),
            ends_on=date(2026, 11, 5),
            timezone="Europe/Amsterdam",
        )
        greece = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Greece",
            destination="Greece",
            starts_on=date(2026, 12, 1),
            ends_on=date(2026, 12, 5),
            timezone="Europe/Athens",
        )
        row = await uow.session.get(Conversation, message.conversation_id)
        row.metadata_json = {
            "active_trip_id": str(amsterdam.id),
            "trip_interests": {str(greece.id): {"text": "seafood"}},
            "itinerary_question": {
                "trip_id": str(amsterdam.id),
                "query": "Plan Amsterdam",
                "destination": "Amsterdam",
                "answers": {"interests": ["canals"]},
                "token": "amsterdam-workload",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
        }

    paused = await plan_reply(
        coordinator,
        source.model_copy(update={"envelope_id": uuid4(), "text": "pause"}),
    )
    assert "Amsterdam" in paused and "paused" in paused

    greece_reply = await plan_reply(
        coordinator,
        source.model_copy(
            update={"envelope_id": uuid4(), "text": "recommend a restaurant in Greece"}
        ),
    )
    assert "Greece" in greece_reply
    assert "Amsterdam is on hold" in greece_reply
    assert provider.search.await_count == 1
    recommendation_request = provider.search.await_args.args[0]
    assert recommendation_request.context.trip_id == greece.id
    assert recommendation_request.context.destination == "Greece"
    assert recommendation_request.user_id == owner

    unknown = await plan_reply(
        coordinator,
        source.model_copy(update={"envelope_id": uuid4(), "text": "resume Atlantis"}),
    )
    assert "still active" in unknown

    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        metadata = row.metadata_json
        assert metadata["active_trip_id"] == str(greece.id)
        assert metadata["itinerary_question"] is None
        assert metadata["shelved_workloads"][str(amsterdam.id)]["state"]["itinerary_question"][
            "answers"
        ] == {"interests": ["canals"]}
        assert not list(await uow.session.scalars(select(TripItem)))

    resumed = await plan_reply(
        coordinator,
        source.model_copy(
            update={
                "envelope_id": uuid4(),
                "text": "Oh also, can you help me with Amsterdam still?",
            }
        ),
    )
    assert "Amsterdam is active again" in resumed

    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        metadata = row.metadata_json
        assert metadata["active_trip_id"] == str(amsterdam.id)
        assert metadata["itinerary_question"]["trip_id"] == str(amsterdam.id)
        assert metadata["itinerary_question"]["answers"] == {"interests": ["canals"]}
        assert metadata["shelved_workloads"][str(greece.id)]["state"]["recommendation_options"][
            "trip_id"
        ] == str(greece.id)

    await plan_reply(
        coordinator,
        source.model_copy(
            update={"envelope_id": uuid4(), "text": "recommend a restaurant in Greece"}
        ),
    )
    assert provider.search.await_count == 2
    resumed_without_name = await plan_reply(
        coordinator,
        source.model_copy(update={"envelope_id": uuid4(), "text": "resume"}),
    )
    assert "Amsterdam is active again" in resumed_without_name


@pytest.mark.asyncio
async def test_pending_destination_does_not_hijack_named_plan_query(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory, itinerary_base_url="https://example.com")
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await coordinator.persist_message(source, thread_id=source.external_thread_id)
    async with UnitOfWork(factory) as uow:
        paris = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Paris",
            destination="Paris",
            starts_on=date(2026, 10, 4),
            ends_on=date(2026, 10, 10),
            timezone="Europe/Paris",
        )
        row = await uow.session.get(Conversation, message.conversation_id)
        row.metadata_json = {
            "active_trip_id": str(paris.id),
            "pending_trip_creation": {"destination": "", "awaiting": "destination"},
        }

    destination_prompt = await plan_reply(
        coordinator,
        source.model_copy(
            update={
                "envelope_id": UUID("00000000-0000-0000-0000-000000000780"),
                "text": "I want to go to Mumbai",
            }
        ),
    )
    assert "I have Mumbai as the destination" in destination_prompt

    paris_reply = await plan_reply(
        coordinator,
        source.model_copy(
            update={
                "envelope_id": UUID("00000000-0000-0000-0000-000000000781"),
                "text": "What is my Paris plan",
            }
        ),
    )
    assert paris_reply.startswith("Paris\n")
    assert "Mumbai" not in paris_reply
    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        assert row.metadata_json["pending_trip_creation"] is None


@pytest.mark.asyncio
async def test_new_trip_date_reply_uses_pending_destination(engine):  # noqa: F811
    factory, tenant, _, owner, _ = await setup(engine)
    runtime = runtime_for(factory, [])

    async def send(text):
        incoming = envelope(tenant, text).model_copy(update={"user_id": owner})
        job = await receive(
            runtime.coordinator,
            incoming,
            "whatsapp",
            incoming.external_message_id,
            {"text": text},
            incoming.external_thread_id,
        )
        assert await process(runtime, tenant, UUID(job["work_id"])) == "completed"
        async with factory() as session:
            row = await session.scalar(
                select(OutboundDelivery).order_by(OutboundDelivery.created_at.desc()).limit(1)
            )
            return row.message

    first = await send("Plan a new trip to Amsterdam")
    assert "i have amsterdam as the destination" in first["text"].casefold()

    second = await send("oct 10 - 15")
    assert "Created your Amsterdam trip" in second["text"]
    assert "Oct 10–15, 2026" in second["text"]
    assert "one photo here within 24 hours" in second["text"]
    async with UnitOfWork(factory) as uow:
        conversation = await uow.session.scalar(
            select(Conversation).where(
                Conversation.tenant_id == tenant,
                Conversation.owner_user_id == owner,
            )
        )
        pending_card = conversation.metadata_json["pending_trip_card"]
        assert pending_card["trip_id"] == conversation.metadata_json["active_trip_id"]
        assert datetime.fromisoformat(pending_card["expires_at"]) > datetime.now(UTC)


@pytest.mark.asyncio
async def test_replan_proposal_accept_refresh_followup_and_undo(engine, monkeypatch):  # noqa: F811
    import json

    from vayca_agent.db.models import (
        PlaceRecord,
        RecommendationCandidateRecord,
        RecommendationRequestRecord,
    )
    from vayca_agent.recommendation.models import SightseeingPreferences
    from vayca_agent.services.itinerary_replanning import (
        ReplanAccept,
        ReplanInput,
        apply_replan,
        create_replan_proposal,
    )
    from vayca_agent.services.sightseeing import build_day_draft

    factory, tenant, _, owner, _ = await setup(engine)
    coordinator = ApplicationCoordinator(factory)
    source = envelope(tenant, "").model_copy(update={"user_id": owner})
    message, _ = await coordinator.persist_message(source, thread_id=source.external_thread_id)
    day = date(2030, 1, 2)
    frozen_now = datetime(2030, 1, 1, 12, tzinfo=UTC)
    canonical_place_ids = [uuid4() for _ in range(6)]
    recommendation_request_id = uuid4()
    options = [
        {
            "title": f"Museum {index}",
            "kind": "activity",
            "location": "Paris, France",
            "source_url": f"https://example.com/museum/{index}",
            "source_title": "Synthetic city guide",
            "latitude": 48.85 + index * 0.0001,
            "longitude": 2.3,
            "categories": ["museum"],
            "verification_level": "checked",
            "place_id": f"ChIJmuseum{index}",
            "canonical_place_id": str(canonical_place_ids[index]),
            "provenance": {
                "provider": "google_places",
                "provider_id": f"ChIJmuseum{index}",
                "recommendation_request_id": str(recommendation_request_id),
            },
        }
        for index in range(6)
    ]
    async with UnitOfWork(factory) as uow:
        trip = await uow.repo.create_trip(
            tenant,
            owner_user_id=owner,
            name="Paris",
            destination="Paris",
            starts_on=day,
            ends_on=day,
            timezone="Europe/Paris",
        )
        await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanInput(
                title="Long walking activity",
                kind="activity",
                status="planned",
                location="Paris, France",
                starts_local="2030-01-02T13:00",
                duration_minutes=120,
                timezone="Europe/Paris",
            ),
        )
        await save_plan(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanInput(
                title="Dinner",
                kind="dining",
                status="booked",
                location="Paris, France",
                starts_local="2030-01-02T19:30",
                duration_minutes=60,
                timezone="Europe/Paris",
            ),
        )
        uow.session.add_all(
            [
                PlaceRecord(
                    id=place_id,
                    tenant_id=tenant,
                    canonical_name=f"Museum {index}",
                    normalized_name=f"museum {index}",
                    primary_category="museum",
                )
                for index, place_id in enumerate(canonical_place_ids)
            ]
        )
        await uow.session.flush()
        uow.session.add(
            RecommendationRequestRecord(
                id=recommendation_request_id,
                tenant_id=tenant,
                user_id=owner,
                trip_id=trip.id,
                query="museum",
                entity_type="attraction",
                pack_id="test",
                pack_version=1,
                ranking_strategy="test",
                ranking_version="test",
                status="completed",
                retrieved_count=6,
                filtered_count=0,
                filter_reasons={},
                context_snapshot={},
                taste_evidence_keys=[],
                data_provenance={},
            )
        )
        await uow.session.flush()
        uow.session.add_all(
            [
                RecommendationCandidateRecord(
                    tenant_id=tenant,
                    recommendation_request_id=recommendation_request_id,
                    provider="google_places",
                    provider_id=f"ChIJmuseum{index}",
                    entity_type="attraction",
                    canonical_place_id=place_id,
                    retrieval_position=index,
                    passed_filters=True,
                    rank_position=index + 1,
                    place_snapshot={},
                    data_provenance={},
                )
                for index, place_id in enumerate(canonical_place_ids)
            ]
        )
        await uow.session.flush()
        view = await agenda(uow.repo, tenant, owner, trip.id)
        draft = {
            "draft_id": str(uuid4()),
            "version": 1,
            "options": options,
            "itinerary": build_day_draft(
                options,
                {
                    "trip": {
                        "starts_on": day.isoformat(),
                        "ends_on": day.isoformat(),
                        "timezone": "Europe/Paris",
                        "destination": "Paris",
                    },
                    "items": view["items"],
                },
                SightseeingPreferences(famous_share=0, stops_per_day=2),
            ),
        }
        row = await uow.session.get(Conversation, message.conversation_id)
        row.metadata_json = {
            "active_trip_id": str(trip.id),
            "itinerary_drafts": {str(trip.id): draft},
        }
        token = await issue_grant(uow.repo, source, trip.id)
        proposal = await create_replan_proposal(
            uow.repo,
            row,
            tenant_id=tenant,
            user_id=owner,
            trip_id=trip.id,
            view=view,
            data=ReplanInput(
                text="I'm tired. Make this afternoon easier, but keep dinner.",
                day=day,
                request_id=uuid4(),
            ),
            now=frozen_now,
        )
        before = await uow.repo.list_trip_items(tenant, trip.id)
        assert len(before) == 2
        assert proposal["options"]
        assert proposal["affected_item_ids"]
        assert proposal["preserved_item_ids"]

    option = next(
        option
        for option in proposal["options"]
        if option.get("plans") and option["plans"][0]["title"] == "Museum 0"
    )
    accept = ReplanAccept(
        proposal_id=UUID(proposal["proposal_id"]),
        option_id=option["id"],
        expected_revision=datetime.fromisoformat(proposal["input_revision"]),
        request_id=uuid4(),
    )
    from copy import deepcopy

    from vayca_agent.db.repositories import TenantScopeError
    from vayca_agent.services import itinerary_replanning
    from vayca_agent.services.plans import PlanConflict

    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        with pytest.raises(TenantScopeError):
            await apply_replan(
                uow.repo,
                tenant,
                owner,
                trip.id,
                row,
                accept.model_copy(update={"actor_user_id": uuid4()}),
            )
        original_metadata = deepcopy(row.metadata_json)
        invalid_metadata = deepcopy(original_metadata)
        invalid_metadata["replan_proposal"]["preserved_item_ids"].append(str(uuid4()))
        row.metadata_json = invalid_metadata
        with pytest.raises(PlanConflict, match="preserved"):
            await apply_replan(uow.repo, tenant, owner, trip.id, row, accept)
        time_metadata = deepcopy(original_metadata)
        time_metadata["replan_proposal"]["expires_at"] = "2031-01-01T00:00:00+00:00"
        row.metadata_json = time_metadata

        class AfterActivityStarted(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2030, 1, 2, 12, tzinfo=UTC).astimezone(tz)

        with monkeypatch.context() as patch:
            patch.setattr(itinerary_replanning, "datetime", AfterActivityStarted)
            with pytest.raises(PlanConflict, match="no longer editable and future"):
                await apply_replan(uow.repo, tenant, owner, trip.id, row, accept)
        row.metadata_json = original_metadata
        unchanged = await agenda(uow.repo, tenant, owner, trip.id)
        assert {item["title"]: item["status"] for item in unchanged["items"]} == {
            "Long walking activity": "planned",
            "Dinner": "booked",
        }
        result = await apply_replan(uow.repo, tenant, owner, trip.id, row, accept)
        statuses = {item["title"]: item["status"] for item in result["items"]}
        assert statuses["Long walking activity"] == "cancelled"
        assert statuses["Dinner"] == "booked"
        assert any(
            item["status"] == "planned" and item["title"].startswith("Museum")
            for item in result["items"]
        )
        saved_museum = next(item for item in result["items"] if item["title"] == "Museum 0")
        assert saved_museum["provenance"]["canonical_place_id"] == str(canonical_place_ids[0])
        assert result["change"]["after_revision"] == result["trip"]["revision"]

    refreshed = json.loads((await get_agenda((coordinator, (tenant, owner, trip.id), token))).body)
    assert any(
        item["title"].startswith("Museum") and item["status"] == "planned"
        for item in refreshed["items"]
    )
    assert any(
        item["title"] == "Dinner" and item["status"] == "booked" for item in refreshed["items"]
    )
    followup = await plan_reply(
        coordinator,
        source.model_copy(
            update={
                "envelope_id": uuid4(),
                "external_message_id": "replan-followup",
                "text": "What's my plan?",
            }
        ),
    )
    assert "Museum" in followup and "Dinner" in followup

    async with UnitOfWork(factory) as uow:
        row = await uow.session.get(Conversation, message.conversation_id)
        repeated = await apply_replan(uow.repo, tenant, owner, trip.id, row, accept)
        assert repeated["change"]["already_applied"] is True
        undo = await undo_plans(
            uow.repo,
            tenant,
            owner,
            trip.id,
            PlanUndo(
                snapshot_id=UUID(result["change"]["snapshot_id"]),
                expected_revision=datetime.fromisoformat(result["trip"]["revision"]),
                request_id=uuid4(),
            ),
        )
        restored = {item["title"]: item["status"] for item in undo["items"]}
        assert restored["Long walking activity"] == "planned"
        assert restored["Dinner"] == "booked"
        assert any(
            title.startswith("Museum") and status == "cancelled"
            for title, status in restored.items()
        )
        assert await uow.session.scalar(
            select(AuditLog).where(
                AuditLog.tenant_id == tenant,
                AuditLog.entity_id == trip.id,
                AuditLog.event_type == "agent.plan_replanned",
            )
        )
