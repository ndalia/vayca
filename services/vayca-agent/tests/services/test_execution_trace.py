import asyncio
import logging

import pytest

from vayca_agent.services.execution_trace import (
    evaluation_trace,
    execution_span,
    record_trace,
    sanitize_trace,
    traced_execution,
)


def test_private_content_is_never_operational_trace_metadata():
    assert sanitize_trace(
        {
            "user_message": "secret",
            "trip_id": "private",
            "source_data": {"address": "home"},
            "model": "safe-model",
            "tool": "secret token",
            "state_changes": [{"value": "private"}],
            "input_tokens": 12,
            "success": True,
        }
    ) == {"model": "safe-model", "state_changes": 1, "input_tokens": 12, "success": True}
    assert evaluation_trace({"events": [], "provenance": {}}) is None
    assert evaluation_trace(
        {
            "provenance": {
                "training_eligible": True,
                "redaction_status": "redacted",
                "contains_pii": False,
                "consent_version": "v1",
            },
            "user_message": "secret",
            "input_tokens": 12,
        }
    ) == {
        "schema": "vayca.eval-trace.v1",
        "input_tokens": 12,
        "events": [],
    }


@pytest.mark.asyncio
async def test_concurrent_traces_are_isolated_and_failures_do_not_leak(caplog):
    caplog.set_level(logging.INFO)

    @traced_execution("vayca.replan")
    async def run(fail):
        with execution_span("invalidation.resolve") as current:
            record_trace("context.update", state_changes=["private"], user_message="secret")
            await asyncio.sleep(0)
            if fail:
                raise ValueError("private exception details")
            return current["trace_id"]

    results = await asyncio.gather(run(False), run(True), return_exceptions=True)
    assert isinstance(results[1], ValueError)
    records = [r.vayca_execution for r in caplog.records if hasattr(r, "vayca_execution")]
    assert len(records) == 2
    assert len({r["trace_id"] for r in records}) == 2
    assert {r["success"] for r in records} == {True, False}
    assert "private" not in str(records)
    assert "secret" not in str(records)
    with execution_span("bounded") as current:
        for _ in range(150):
            record_trace("response")
    assert len(current["events"]) == 100


def test_production_formatter_keeps_safe_trace_and_drops_unknown_content():
    import json

    from vayca_agent.logging import IdentifierFormatter

    record = logging.LogRecord("vayca_agent", logging.INFO, "", 0, "private", (), None)
    record.vayca_execution = {
        "trace_id": "a" * 32,
        "user_message": "private",
        "success": True,
        "events": [
            {"name": "context.update", "state_changes": 2, "raw": "private"},
            {"name": "private", "model": "not-a-model"},
            {"name": []},
        ],
    }
    output = json.loads(IdentifierFormatter().format(record))
    assert output["event"] == "agent_execution"
    assert output["execution"]["events"] == [{"name": "context.update", "state_changes": 2}]
    assert output["execution"]["trace_id"] == "a" * 32
    assert "private" not in str(output)
