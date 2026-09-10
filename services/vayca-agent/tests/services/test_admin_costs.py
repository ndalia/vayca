from vayca_agent.services.admin_costs import aggregate_cost_events


def test_cost_report_keeps_provider_estimates_separate_and_surfaces_unknown_pricing():
    report = aggregate_cost_events(
        [
            {
                "id": "model-1",
                "provider": "openai",
                "task": "planning",
                "tool": "model call",
                "user_id": "user-1",
                "run_id": "run-1",
                "amount_usd": "0.0042",
                "source": "model_call",
                "calls": 1,
                "input_tokens": 1000,
                "output_tokens": 200,
                "priced": True,
                "status": "success",
                "occurred_at": "2026-09-09T12:00:00+00:00",
            },
            {
                "id": "google-1",
                "provider": "Google APIs",
                "task": "recommendation",
                "tool": "recommendations",
                "user_id": "user-1",
                "run_id": "run-1",
                "amount_usd": "0.039",
                "source": "recommendation_estimate",
                "calls": 2,
                "priced": True,
                "status": "completed",
                "occurred_at": "2026-09-09T12:01:00+00:00",
            },
            {
                "id": "model-2",
                "provider": "openai",
                "task": "research",
                "tool": "model call",
                "user_id": "user-2",
                "run_id": "run-2",
                "amount_usd": "0",
                "source": "model_call",
                "calls": 1,
                "priced": False,
                "status": "success",
                "occurred_at": "2026-09-09T12:02:00+00:00",
            },
        ],
        days=30,
    )

    assert report["totals"] == {
        "known_cost_usd": "0.04320000",
        "model_cost_usd": "0.00420000",
        "external_api_cost_usd": "0.03900000",
        "events": 3,
        "model_calls": 2,
        "provider_calls": 4,
        "runs": 2,
        "users": 2,
        "input_tokens": 1000,
        "output_tokens": 200,
        "unpriced_model_calls": 1,
    }
    assert report["by_provider"][0]["label"] == "Google APIs"
    assert report["by_task"][0]["label"] == "recommendation"
    assert report["runs"][0]["label"] == "run-1"
    assert report["runs"][0]["task"] == "recommendation"
