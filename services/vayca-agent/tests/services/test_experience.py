from vayca_agent.services.experience import (
    jsonl,
    preference_example,
    sft_example,
    trajectory_example,
)


def _run():
    return {
        "context_snapshot": {"task": "weather"},
        "steps": [{"kind": "model_call", "output_state": {"text": "PDT"}}],
        "final_response": {"text": "It will be sunny."},
        "feedback": [{"feedback_type": "thumbs_up"}],
        "provenance": {
            "training_eligible": True,
            "redaction_status": "redacted",
            "consent_version": "consumer-improvement-v1",
        },
    }


def test_exports_require_explicit_redaction_and_are_portable_jsonl():
    run = _run()
    assert sft_example(run) is not None
    assert trajectory_example(run)["outcome"]["text"] == "It will be sunny."
    assert preference_example(
        run, chosen={"text": "PDT"}, rejected={"text": "UTC"}, reason="correct"
    )
    assert sft_example({**run, "provenance": {"training_eligible": False}}) is None
    assert (
        sft_example(
            {**run, "provenance": {"training_eligible": True, "redaction_status": "redacted"}}
        )
        is None
    )
    assert jsonl([{"token": 1}]) == '{"token": 1}\n'
