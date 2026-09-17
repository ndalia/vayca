"""ID-only, bounded LangGraph input and checkpoint state."""

from __future__ import annotations

from typing import TypedDict

MAX_ID_LENGTH = 300
MAX_TEXT_LENGTH = 10_000
MAX_ERROR_LENGTH = 1_000
MAX_ITEMS = 100
MAX_PAYLOAD_KEYS = 50
MAX_PAYLOAD_VALUE_LENGTH = 500


class GraphState(TypedDict, total=False):
    """Resumable state.  It deliberately contains no domain model instances."""

    request_id: str
    tenant_id: str
    user_id: str
    conversation_id: str
    trip_id: str
    event_id: str
    message_id: str
    external_event_id: str
    entrypoint: str
    intent: str
    request_text: str
    # ``text`` is accepted as a small compatibility alias for callers.
    text: str
    event_type: str
    payload: dict[str, object]
    relevant_item_ids: list[str]
    affected_item_ids: list[str]
    disruption_actionable: bool
    disruption_summary: str
    disruption_severity: str
    proposed_action_ids: list[str]
    approval_action_ids: list[str]
    approval_ids: list[str]
    approval_id: str
    approval_response: str
    policy_decision: str
    policy_reason: str
    executed_action_ids: list[str]
    execution_idempotency_keys: list[str]
    execution_status: str
    verification_status: str
    status: str
    persisted: bool
    response_text: str
    error_code: str
    error_message: str
    failure_observation: dict[str, object]


GraphInput = GraphState


def bounded_string(value: object, *, limit: int = MAX_TEXT_LENGTH) -> str:
    """Coerce untrusted scalar input to a bounded string."""

    return str(value)[:limit] if value is not None else ""


def bounded_id(value: object) -> str:
    return bounded_string(value, limit=MAX_ID_LENGTH)


def bounded_ids(values: object, *, limit: int = MAX_ITEMS) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    return [bounded_id(value) for value in values[:limit] if value is not None]


def bounded_payload(value: object) -> dict[str, object]:
    """Keep only small JSON-like payload values needed by deterministic fakes."""

    if not isinstance(value, dict):
        return {}
    result: dict[str, object] = {}
    for key, item in list(value.items())[:MAX_PAYLOAD_KEYS]:
        key_text = bounded_string(key, limit=MAX_ID_LENGTH)
        if isinstance(item, (str, int, float, bool)) or item is None:
            result[key_text] = (
                bounded_string(item, limit=MAX_PAYLOAD_VALUE_LENGTH)
                if isinstance(item, str)
                else item
            )
        elif isinstance(item, (list, tuple)):
            result[key_text] = [
                bounded_string(entry, limit=MAX_PAYLOAD_VALUE_LENGTH)
                if isinstance(entry, str)
                else entry
                for entry in item[:MAX_ITEMS]
                if isinstance(entry, (str, int, float, bool)) or entry is None
            ]
    return result
