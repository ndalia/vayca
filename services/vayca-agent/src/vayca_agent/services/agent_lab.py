"""Private, synthetic conversations for improving the VAYCA agent safely."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID, uuid4, uuid5

from langgraph.types import Command
from sqlalchemy import func, select, text

from vayca_agent.db.models import (
    AgentRun,
    Approval,
    Conversation,
    ExecutionRecord,
    InboundWork,
    Message,
    ModelCall,
    OutboundDelivery,
    ProposedAction,
    Trip,
    UserFeedback,
)
from vayca_agent.db.repositories import NotFoundError, TenantScopeError
from vayca_agent.domain.enums import ApprovalStatus, Channel
from vayca_agent.domain.messages import IncomingEnvelope
from vayca_agent.services.cloud_run_jobs import WorkerTriggerError

LAB_TENANT_ID = UUID("00000000-0000-0000-0000-00000000a001")
LAB_NAMESPACE = UUID("00000000-0000-0000-0000-00000000a002")
LAB_PROVIDER = "private-api"
LAB_THREAD_PREFIX = "agent-lab:"
LAB_MODES = frozenset({"mock", "live"})
DEFAULT_DAILY_MODEL_BUDGET_USD = Decimal("1.00")


class AgentLabBudgetExceeded(ValueError):
    """The lab's recorded live-model estimate has reached its daily limit."""


def _json_safe(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (UUID, datetime, date, Decimal)):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    return value


def _value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


class AgentLab:
    """Operator-facing facade over existing durable VAYCA records."""

    def __init__(
        self,
        runtime: Any,
        *,
        worker_launcher: Any | None = None,
        daily_model_budget_usd: Decimal | str | float | None = None,
    ) -> None:
        self.runtime = runtime
        self.coordinator = getattr(runtime, "coordinator", runtime)
        self.worker_launcher = worker_launcher
        configured_budget = daily_model_budget_usd
        if configured_budget is None:
            configured_budget = getattr(
                getattr(runtime, "settings", None),
                "agent_lab_daily_model_budget_usd",
                DEFAULT_DAILY_MODEL_BUDGET_USD,
            )
        self.daily_model_budget_usd = Decimal(str(configured_budget))

    def _uow(self):
        factory = getattr(self.coordinator, "_unit_of_work", None)
        if not callable(factory):
            raise RuntimeError("agent lab requires the persistence-backed runtime")
        return factory()

    def live_available(self) -> bool:
        router = getattr(self.coordinator, "model_router", None)
        return bool(router is not None and getattr(router, "providers", None))

    async def daily_model_budget(self) -> dict[str, str | bool]:
        """Return today's lab-only estimate from the existing model-call ledger."""

        day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        async with self._uow() as uow:
            await self._lock_budget(uow)
            used = await uow.session.scalar(
                select(func.coalesce(func.sum(ModelCall.estimated_cost), 0)).where(
                    ModelCall.tenant_id == LAB_TENANT_ID,
                    ModelCall.requested_at >= day_start,
                )
            )
        used_usd = Decimal(str(used or 0))
        remaining = max(self.daily_model_budget_usd - used_usd, Decimal("0"))
        return {
            "limit_usd": str(self.daily_model_budget_usd),
            "used_usd": str(used_usd),
            "remaining_usd": str(remaining),
            "blocked": used_usd >= self.daily_model_budget_usd,
        }

    @staticmethod
    async def _lock_budget(uow) -> None:
        """Serialize the small admission check on PostgreSQL."""

        bind = uow.session.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", None) == "postgresql":
            # ponytail: one lab-wide lock is enough for one operator; shard by tenant if usage
            # grows.
            await uow.session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('vayca-agent-lab-daily-budget'))")
            )

    async def _enforce_live_budget(self) -> None:
        snapshot = await self.daily_model_budget()
        if bool(snapshot["blocked"]):
            raise AgentLabBudgetExceeded(
                "the Agent Lab live-model budget is exhausted for today "
                f"({snapshot['limit_usd']} USD)"
            )

    async def _trigger_worker(self) -> dict[str, str]:
        if self.worker_launcher is None:
            return {"status": "not_configured"}
        try:
            result = await self.worker_launcher()
        except WorkerTriggerError:
            return {"status": "failed", "error_code": "WORKER_TRIGGER_FAILED"}
        return {str(key): str(value) for key, value in result.items()}

    async def trigger_worker(self, session_id: UUID, work_id: UUID) -> dict[str, Any]:
        await self.job(session_id, work_id)
        result = await self._trigger_worker()
        return {**result, "session_id": str(session_id), "work_id": str(work_id)}

    @staticmethod
    def _user_id(session_id: UUID) -> UUID:
        return uuid5(LAB_NAMESPACE, f"user:{session_id}")

    @staticmethod
    def _thread_id(session_id: UUID) -> str:
        return f"agent-lab:{session_id}"

    async def _ensure_tenant(self, uow) -> None:
        if await uow.repo.get_tenant(LAB_TENANT_ID) is None:
            await uow.repo.create_tenant(
                "vayca-agent-lab",
                "VAYCA Agent Lab (synthetic)",
                tenant_id=LAB_TENANT_ID,
                metadata={"synthetic": True, "operator_only": True},
            )

    async def create_session(self, mode: str = "mock") -> dict[str, Any]:
        if mode not in LAB_MODES:
            raise ValueError("mode must be mock or live")
        if mode == "live" and not self.live_available():
            raise ValueError("live mode is unavailable until a model router is configured")
        session_id = uuid4()
        user_id = self._user_id(session_id)
        async with self._uow() as uow:
            await self._ensure_tenant(uow)
            await uow.repo.get_or_create_user(
                LAB_TENANT_ID,
                user_id=user_id,
                display_name="Synthetic traveler",
            )
            await uow.repo.create_conversation(
                LAB_TENANT_ID,
                owner_user_id=user_id,
                provider=LAB_PROVIDER,
                channel=Channel.APP,
                external_thread_id=self._thread_id(session_id),
                subject="Agent Lab synthetic conversation",
                conversation_id=session_id,
                metadata={
                    "agent_lab": True,
                    "agent_lab_mode": mode,
                    "synthetic": True,
                },
            )
        return {
            "session_id": str(session_id),
            "mode": mode,
            "live_available": self.live_available(),
            "synthetic": True,
        }

    async def _session(self, session_id: UUID) -> tuple[Conversation, UUID, str]:
        user_id = self._user_id(session_id)
        async with self._uow() as uow:
            conversation = await uow.session.scalar(
                select(Conversation).where(
                    Conversation.tenant_id == LAB_TENANT_ID,
                    Conversation.id == session_id,
                    Conversation.owner_user_id == user_id,
                    Conversation.provider == LAB_PROVIDER,
                    Conversation.channel == Channel.APP,
                    Conversation.status == "active",
                )
            )
            if conversation is None or conversation.metadata_json.get("agent_lab") is not True:
                raise NotFoundError("agent lab session not found")
            mode = str(conversation.metadata_json.get("agent_lab_mode") or "mock")
            if mode not in LAB_MODES:
                raise TenantScopeError("agent lab session has invalid mode")
            return conversation, user_id, mode

    async def reset_session(self, session_id: UUID) -> dict[str, Any]:
        _conversation, _user_id, mode = await self._session(session_id)
        async with self._uow() as uow:
            conversation = await uow.session.scalar(
                select(Conversation).where(
                    Conversation.tenant_id == LAB_TENANT_ID,
                    Conversation.id == session_id,
                    Conversation.owner_user_id == _user_id,
                    Conversation.status == "active",
                )
            )
            if conversation is None:
                raise NotFoundError("agent lab session not found")
            conversation.status = "reset"
            conversation.metadata_json = {
                **conversation.metadata_json,
                "reset": True,
                "reset_at": datetime.now(UTC).isoformat(),
            }
        return await self.create_session(mode)

    async def send_message(
        self, session_id: UUID, text: str, *, external_message_id: str | None = None
    ) -> dict[str, Any]:
        _conversation, user_id, mode = await self._session(session_id)
        if mode == "live" and not self.live_available():
            raise ValueError("live mode is unavailable until a model router is configured")
        if mode == "live":
            await self._enforce_live_budget()
        request_id = uuid4()
        external_message_id = external_message_id or str(request_id)
        thread_id = self._thread_id(session_id)
        envelope = IncomingEnvelope(
            tenant_id=LAB_TENANT_ID,
            user_id=user_id,
            channel=Channel.APP,
            provider=LAB_PROVIDER,
            external_message_id=external_message_id,
            external_thread_id=thread_id,
            sender=str(user_id),
            recipients=[],
            text=text,
            timestamp=datetime.now(UTC),
            metadata={
                "conversation_id": str(session_id),
                "agent_lab_session_id": str(session_id),
                "agent_lab_mode": mode,
                "request_id": str(request_id),
                "thread_id": thread_id,
            },
        )
        result = await self.runtime.process_message(envelope, thread_id)
        worker_trigger = await self._trigger_worker()
        return {
            **_json_safe(result),
            "status_url": f"/v1/admin/lab/jobs/{result['work_id']}?session_id={session_id}",
            "session_id": str(session_id),
            "worker_trigger": worker_trigger,
        }

    async def job(self, session_id: UUID, work_id: UUID) -> dict[str, Any]:
        _conversation, user_id, _mode = await self._session(session_id)
        result = await self.runtime.get_message_job(LAB_TENANT_ID, user_id, work_id)
        return {**_json_safe(result), "session_id": str(session_id)}

    async def approve(
        self, session_id: UUID, approval_id: UUID, *, approved: bool, response: str
    ) -> dict[str, Any]:
        _conversation, user_id, _mode = await self._session(session_id)
        async with self._uow() as uow:
            approval = await uow.session.scalar(
                select(Approval)
                .join(
                    Trip,
                    (Trip.id == Approval.trip_id) & (Trip.tenant_id == Approval.tenant_id),
                )
                .where(
                    Approval.tenant_id == LAB_TENANT_ID,
                    Approval.id == approval_id,
                    Approval.requested_by_user_id == user_id,
                    Trip.owner_user_id == user_id,
                )
            )
            if approval is None:
                raise NotFoundError("agent lab approval not found")
            if _value(approval.status) != ApprovalStatus.PENDING.value:
                raise ValueError("approval has already been resolved")
        result = await self.runtime.resume_approval(
            LAB_TENANT_ID,
            user_id,
            approval_id,
            Command(resume={"approved": approved, "response": response[:10_000]}),
        )
        result = _json_safe(result)
        work_id = result.get("work_id") if isinstance(result, Mapping) else None
        if work_id:
            result["status_url"] = f"/v1/admin/lab/jobs/{work_id}?session_id={session_id}"
            result["worker_trigger"] = await self._trigger_worker()
        result["session_id"] = str(session_id)
        return result

    async def feedback(
        self,
        session_id: UUID,
        *,
        run_id: UUID,
        helpful: bool,
        correction: str | None,
    ) -> dict[str, Any]:
        conversation, user_id, _mode = await self._session(session_id)
        async with self._uow() as uow:
            run = await uow.session.scalar(
                select(AgentRun).where(
                    AgentRun.tenant_id == LAB_TENANT_ID,
                    AgentRun.user_id == user_id,
                    AgentRun.conversation_id == conversation.id,
                    AgentRun.id == run_id,
                )
            )
            if run is None:
                raise NotFoundError("agent lab run not found")
        store = getattr(self.coordinator, "experience_store", None)
        if store is None:
            raise RuntimeError("experience storage is not configured")
        await store.record_feedback(
            tenant_id=LAB_TENANT_ID,
            user_id=user_id,
            run_id=run_id,
            feedback_type="agent_lab",
            dimension="overall",
            sentiment="positive" if helpful else "negative",
            text=correction,
            payload={"session_id": str(session_id), "helpful": helpful, "reviewed": False},
        )
        return {"recorded": True, "session_id": str(session_id), "run_id": str(run_id)}

    @staticmethod
    def _question_key(text: str) -> str | None:
        lowered = text.casefold()
        if "where are you going" in lowered or "city or region" in lowered:
            return "destination"
        if "start and end dates" in lowered or "exact dates" in lowered:
            return "dates"
        return None

    @classmethod
    def _transcript_message(cls, row: Message) -> dict[str, Any]:
        return {
            "id": str(row.id),
            "role": "assistant" if row.direction == "outbound" else "user",
            "text": row.text,
            "at": row.occurred_at.isoformat(),
            "question_key": cls._question_key(row.text) if row.direction == "outbound" else None,
            "run_id": row.metadata_json.get("agent_run_id"),
        }

    async def view(self, session_id: UUID) -> dict[str, Any]:
        conversation, user_id, mode = await self._session(session_id)
        async with self._uow() as uow:
            messages = list(
                (
                    await uow.session.scalars(
                        select(Message)
                        .where(
                            Message.tenant_id == LAB_TENANT_ID,
                            Message.conversation_id == conversation.id,
                            Message.provider == LAB_PROVIDER,
                        )
                        .order_by(Message.occurred_at, Message.created_at, Message.id)
                    )
                ).all()
            )
            deliveries = list(
                (
                    await uow.session.scalars(
                        select(OutboundDelivery).where(
                            OutboundDelivery.tenant_id == LAB_TENANT_ID,
                            OutboundDelivery.user_id == user_id,
                            OutboundDelivery.provider == LAB_PROVIDER,
                        )
                    )
                ).all()
            )
            deliveries = [
                row
                for row in deliveries
                if (row.message or {}).get("thread_id") == conversation.external_thread_id
            ]
            work_rows = list(
                (
                    await uow.session.scalars(
                        select(InboundWork).where(
                            InboundWork.tenant_id == LAB_TENANT_ID,
                            InboundWork.user_id == user_id,
                            InboundWork.provider.in_((LAB_PROVIDER, "private-approval")),
                        )
                    )
                ).all()
            )
            work_rows = [
                row
                for row in work_rows
                if row.envelope.get("metadata", {}).get("agent_lab_session_id") == str(session_id)
                or row.thread_id == conversation.external_thread_id
            ]
            runs = list(
                (
                    await uow.session.scalars(
                        select(AgentRun)
                        .where(
                            AgentRun.tenant_id == LAB_TENANT_ID,
                            AgentRun.user_id == user_id,
                            AgentRun.conversation_id == conversation.id,
                        )
                        .order_by(AgentRun.created_at, AgentRun.id)
                    )
                ).all()
            )
            run_ids = [run.id for run in runs]
            calls = (
                list(
                    (
                        await uow.session.scalars(
                            select(ModelCall).where(
                                ModelCall.tenant_id == LAB_TENANT_ID,
                                ModelCall.run_id.in_(run_ids),
                            )
                        )
                    ).all()
                )
                if run_ids
                else []
            )
            feedback = (
                list(
                    (
                        await uow.session.scalars(
                            select(UserFeedback).where(
                                UserFeedback.tenant_id == LAB_TENANT_ID,
                                UserFeedback.run_id.in_(run_ids),
                            )
                        )
                    ).all()
                )
                if run_ids
                else []
            )
            approvals = list(
                (
                    await uow.session.scalars(
                        select(Approval)
                        .join(
                            Trip,
                            (Trip.id == Approval.trip_id) & (Trip.tenant_id == Approval.tenant_id),
                        )
                        .where(
                            Approval.tenant_id == LAB_TENANT_ID,
                            Approval.requested_by_user_id == user_id,
                            Trip.owner_user_id == user_id,
                        )
                    )
                ).all()
            )
            action_ids = [approval.proposed_action_id for approval in approvals]
            actions = (
                list(
                    (
                        await uow.session.scalars(
                            select(ProposedAction).where(
                                ProposedAction.tenant_id == LAB_TENANT_ID,
                                ProposedAction.id.in_(action_ids),
                            )
                        )
                    ).all()
                )
                if action_ids
                else []
            )
            action_by_id = {action.id: action for action in actions}
            executions = (
                list(
                    (
                        await uow.session.scalars(
                            select(ExecutionRecord).where(
                                ExecutionRecord.tenant_id == LAB_TENANT_ID,
                                ExecutionRecord.proposed_action_id.in_(action_ids),
                            )
                        )
                    ).all()
                )
                if action_ids
                else []
            )
            active_trip_id = conversation.metadata_json.get("active_trip_id")
            trips = list(
                await uow.session.scalars(
                    select(Trip)
                    .where(Trip.tenant_id == LAB_TENANT_ID, Trip.owner_user_id == user_id)
                    .order_by(Trip.starts_on, Trip.id)
                )
            )
            trip = (
                await uow.session.scalar(
                    select(Trip).where(
                        Trip.tenant_id == LAB_TENANT_ID,
                        Trip.id == active_trip_id,
                        Trip.owner_user_id == user_id,
                    )
                )
                if active_trip_id
                else None
            )

        transcript = [self._transcript_message(row) for row in messages]
        transcript.extend(
            {
                "id": str(row.id),
                "role": "assistant",
                "text": row.message.get("text", ""),
                "at": row.created_at.isoformat(),
                "question_key": self._question_key(row.message.get("text", "")),
                "run_id": row.message.get("metadata", {}).get("agent_run_id"),
                "delivery_status": row.status,
            }
            for row in deliveries
        )
        transcript.sort(key=lambda item: (item["at"], item["id"]))
        pending = conversation.metadata_json.get("pending_trip_creation") or {}
        final_state = {
            "trip_created": trip is not None,
            "pending_question": pending.get("awaiting") if isinstance(pending, Mapping) else None,
            "active_trip_id": str(trip.id) if trip is not None else None,
            "destination": trip.destination if trip is not None else None,
            "starts_on": str(trip.starts_on) if trip is not None else None,
            "ends_on": str(trip.ends_on) if trip is not None else None,
            "trip_count": len(trips),
            "trip_destinations": [item.destination for item in trips],
        }
        return {
            "session_id": str(session_id),
            "mode": mode,
            "live_available": self.live_available(),
            "daily_model_budget": await self.daily_model_budget(),
            "synthetic": True,
            "transcript": transcript,
            "jobs": [
                {
                    "work_id": str(row.id),
                    "status": row.status,
                    "stage": row.stage,
                    "attempts": row.attempts,
                    "error_code": row.error_code,
                    "approval_ids": row.result.get("approval_ids", []),
                }
                for row in work_rows
            ],
            "approvals": [
                {
                    "id": str(row.id),
                    "status": _value(row.status),
                    "title": action_by_id[row.proposed_action_id].title
                    if row.proposed_action_id in action_by_id
                    else None,
                    "description": action_by_id[row.proposed_action_id].description
                    if row.proposed_action_id in action_by_id
                    else None,
                    "action_type": _value(action_by_id[row.proposed_action_id].action_type)
                    if row.proposed_action_id in action_by_id
                    else None,
                }
                for row in approvals
            ],
            "approval_outcomes": {
                "pending": sum(_value(row.status) == "pending" for row in approvals),
                "decisions": [
                    {"approval_id": str(row.id), "status": _value(row.status)}
                    for row in approvals
                    if _value(row.status) != "pending"
                ],
                "executions": [
                    {"execution_id": str(row.id), "status": _value(row.status)}
                    for row in executions
                ],
            },
            "runs": [
                {
                    "run_id": str(run.id),
                    "status": run.status,
                    "task_type": run.task_type,
                    "initial_model": run.initial_model,
                    "final_model": run.final_model,
                    "initial_tier": run.initial_tier,
                    "final_tier": run.final_tier,
                    "tokens": {
                        "input": run.total_input_tokens,
                        "output": run.total_output_tokens,
                        "cached": run.total_cached_tokens,
                    },
                    "estimated_cost": str(run.estimated_cost),
                    "latency_ms": run.latency_ms,
                    "model_calls": sum(call.run_id == run.id for call in calls),
                    "feedback_count": sum(item.run_id == run.id for item in feedback),
                    "prompt_version": run.prompt_version,
                    "policy_version": run.policy_version,
                    "router_version": run.router_version,
                }
                for run in runs
            ],
            "feedback": [
                {
                    "id": str(item.id),
                    "run_id": str(item.run_id),
                    "helpful": item.sentiment == "positive",
                    "correction": item.text,
                    "at": item.created_at.isoformat(),
                }
                for item in feedback
            ],
            "final_state": final_state,
        }

    async def export_case(
        self,
        session_id: UUID,
        *,
        expected: Mapping[str, Any],
        reviewed: bool,
    ) -> dict[str, Any]:
        view = await self.view(session_id)
        conversation = [
            {"role": item["role"], "text": item["text"]}
            for item in view["transcript"]
            if item["role"] in {"user", "assistant"}
        ]
        source_run_id = view["runs"][-1]["run_id"] if view["runs"] else None
        corrections = [item["correction"] for item in view["feedback"] if item.get("correction")]
        return {
            "case_id": f"agent-lab.{session_id}",
            "title": "Agent Lab reviewed conversation",
            "tags": ["agent-lab", view["mode"]],
            "conversation": conversation,
            "input_state": {"mode": view["mode"], "synthetic": True},
            "expected": dict(expected),
            "source_run_id": source_run_id,
            "severity": "review",
            "provenance": {
                "source": "agent_lab",
                "source_session_id": str(session_id),
                "reviewed": reviewed,
                "feedback_corrections": corrections,
                "provider_dependent": view["mode"] == "live",
            },
            "eval_version": "eval-v2-conversation",
        }

    async def export_jsonl(
        self,
        session_id: UUID,
        *,
        expected: Mapping[str, Any],
        reviewed: bool,
    ) -> str:
        case = await self.export_case(session_id, expected=expected, reviewed=reviewed)
        return json.dumps(case, sort_keys=True, default=str) + "\n"
