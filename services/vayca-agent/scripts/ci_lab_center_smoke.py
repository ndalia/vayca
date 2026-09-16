"""Real browser + API + worker smoke; disposable local DB, no paid model calls."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from ci_lab_browser_smoke import (
    SERVICE_ROOT,
    SmokeError,
    _environment,
    _prepare_database,
    _stop,
    _wait_for_ready,
)


def main() -> int:
    from playwright.sync_api import sync_playwright

    environment, database_url, _, port = _environment()
    base = f"http://127.0.0.1:{port}"
    environment.update(
        AGENT_LAB_ACCOUNTS_ENABLED="true",
        AGENT_LAB_OWNER_EMAIL="owner@example.test",
        AGENT_LAB_BASE_URL=base,
        OPENAI_API_KEY="",
        RESEND_API_KEY="",
        RESEND_FROM_EMAIL="",
        AGENT_LAB_WORKER_PROJECT_ID="",
        AGENT_LAB_WORKER_JOB_NAME="",
        PUBLIC_CHANNEL_ONLY="false",
    )
    _prepare_database(database_url, environment)
    process = subprocess.Popen(
        [sys.executable, "scripts/run_lab.py", "--port", str(port), "--ready-timeout", "60"],
        cwd=SERVICE_ROOT,
        env=environment,
        start_new_session=True,
    )
    output = Path(os.environ.get("LAB_SCREENSHOTS_DIR", "lab/runs/browser-smoke"))
    output.mkdir(parents=True, exist_ok=True)
    try:
        _wait_for_ready(base, process)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(viewport={"width": 390, "height": 844})
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base + "/admin/lab")
            page.locator("#owner-setup").click()
            page.locator("#email").fill("owner@example.test")
            page.locator("#password").fill("local-test-password-123")
            page.locator("#password-confirm").fill("local-test-password-123")
            page.locator("#admin-password").fill(environment["ADMIN_PASSWORD"])
            page.locator("#login-submit").click()
            page.wait_for_url(base + "/admin/lab")
            page.locator("#panel-overview").wait_for(state="visible")
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Ready in mock mode')"
            )
            assert page.locator("#quick-run-evaluation").is_visible()

            def click_nav(selector):
                toggle = page.locator("#nav-toggle")
                if toggle.is_visible() and toggle.get_attribute("aria-expanded") != "true":
                    toggle.click()
                    page.locator("#lab-sidebar.is-open").wait_for(state="visible")
                link = page.locator(selector).first
                link.click()

            click_nav("a[data-view='playground']")
            page.locator("#panel-playground").wait_for(state="visible")
            page.locator("#new-session").click()
            page.wait_for_function(
                "() => document.querySelector('#status').textContent.includes('Ready in mock mode')"
            )
            click_nav("a[data-view='runs']")
            page.locator("#panel-evaluations").wait_for(state="visible")
            click_nav("a[data-view='tools']")
            page.locator("#panel-tools").wait_for(state="visible")
            click_nav("a[data-view='settings']")
            page.locator("#panel-settings").wait_for(state="visible")
            click_nav("a[data-view='scenarios']")
            page.locator(".inspect-scenario").first.click()
            page.locator("#scenario-dialog").wait_for(state="visible")
            assert page.locator("#scenario-dialog-body").inner_text().strip()
            page.locator("#scenario-close").click()
            # The owner workspace and durable run UI must remain connected.
            assert page.locator("a[href='/admin/lab/launch']").count() > 0
            click_nav("a[data-view='playground']")
            page.locator("#message").fill("Plan my trip")
            page.locator("#send").click()
            page.wait_for_url(base + "/admin/lab/launch")
            assert page.locator("#plan-message").input_value() == "Plan my trip"
            page.locator("#execution-mode").select_option("offline")
            page.locator("#run-plan").click()
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')",
                timeout=90000,
            )
            first_run_url = page.url
            page.reload()
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')"
            )
            assert page.url == first_run_url
            page.locator("#execution-mode").select_option("offline")
            with page.expect_response(
                lambda response: (
                    response.request.method == "POST"
                    and response.url.endswith("/v1/admin/lab/runs")
                )
            ) as launched:
                page.locator("#run-repair").click()
            assert launched.value.json()["run"]["kind"] == "replanning"
            page.wait_for_function(
                "() => document.querySelector('#debugger-title').textContent.includes('replanning')"
                " && document.querySelector('#run-summary').textContent.includes('completed')",
                timeout=90000,
            )
            assert "Agent checks: failed" in page.locator("#run-summary").inner_text()
            page.locator('[name="repair-source"][value="generated"]').check()
            page.locator("#simulation-family").select_option("cascading_disruption_family_v1")
            page.locator("#case-seed").fill("91")
            page.locator("#case-count").fill("3")
            with page.expect_response("**/simulations/preview?*") as previewed:
                page.locator("#preview-cases").click()
            preview = previewed.value.json()
            assert len(preview["cases"]) == 3
            assert preview["configuration"]["family_id"] == "cascading_disruption_family_v1"
            page.locator("#simulation-preview").wait_for(state="visible")
            page.locator("#version-title").fill("Saved cascading case")
            with page.expect_response(
                lambda response: (
                    response.request.method == "POST"
                    and response.url.endswith("/v1/admin/lab/scenario-versions")
                )
            ) as saved:
                page.locator("#save-version").click()
            saved_payload = saved.value.json()
            assert saved_payload["version"]["scenario"] == preview["cases"][0]["scenario"]
            page.locator("#scenario-version-detail").wait_for(state="visible")
            assert "Saved cascading case" in page.locator("#scenario-version-detail").inner_text()
            with page.expect_response(
                lambda response: (
                    response.request.method == "POST"
                    and response.url.endswith("/v1/admin/lab/runs")
                )
            ) as version_run:
                page.locator("#run-repair").click()
            version_body = version_run.value.request.post_data_json
            assert version_body["kind"] == "replanning"
            assert version_body["scenario_version_id"] == saved_payload["version"]["id"]
            assert "scenario" not in version_body
            first_version_run = version_run.value.json()["run"]
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')",
                timeout=90000,
            )
            with page.expect_response(
                lambda response: (
                    response.request.method == "POST"
                    and response.url.endswith("/v1/admin/lab/runs")
                )
            ) as second_version_run_response:
                page.locator("#run-repair").click()
            second_version_body = second_version_run_response.value.request.post_data_json
            second_version_run = second_version_run_response.value.json()["run"]
            assert second_version_body["kind"] == "replanning"
            assert second_version_body["scenario_version_id"] == saved_payload["version"]["id"]
            assert "scenario" not in second_version_body
            assert second_version_run["id"] != first_version_run["id"]
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')",
                timeout=90000,
            )
            page.locator("#refresh-runs").click()
            page.wait_for_function(
                "(runId) => Array.from(document.querySelector('#baseline-run').options)"
                ".some((option) => option.value === runId)",
                arg=first_version_run["id"],
            )
            page.locator("#baseline-run").select_option(first_version_run["id"])
            with page.expect_response(
                lambda response: (
                    response.request.method == "GET" and "/compare?baseline_id=" in response.url
                )
            ) as compared:
                page.locator("#compare-run").click()
            comparison = compared.value.json()["comparison"]
            assert comparison["comparable"] is True
            assert comparison["reason"] == "exact_scenario_match"
            assert comparison["baseline_run_id"] == first_version_run["id"]
            assert comparison["candidate_run_id"] == second_version_run["id"]
            assert comparison["findings"]
            assert "failed" in json.dumps(comparison["findings"]).lower()
            page.wait_for_function(
                "() => document.querySelector('#run-comparison').textContent"
                ".includes('Comparable runs')"
            )
            comparison_text = page.locator("#run-comparison").inner_text()
            assert "exact_scenario_match" in comparison_text
            assert "failed" in comparison_text.lower()
            page.locator("#advice-panel").wait_for(state="visible")
            advice_text = page.locator("#advice-panel").inner_text()
            assert "Review required" in advice_text
            assert "rule-based advice" in advice_text
            page.locator("#regression-title").fill("Review saved cascading case")
            with page.expect_response(
                lambda response: (
                    response.request.method == "POST" and response.url.endswith("/regression")
                )
            ) as regression:
                page.locator("#save-regression").click()
            assert regression.value.json()["version"]["title"] == "Review saved cascading case"
            page.locator('[name="repair-source"][value="generated"]').check()
            with page.expect_response(
                lambda response: (
                    response.request.method == "POST"
                    and response.url.endswith("/v1/admin/lab/runs")
                )
            ) as generated:
                page.locator("#run-repair").click()
            assert generated.value.json()["run"]["configuration"] == preview["configuration"]
            page.wait_for_function(
                "() => document.querySelector('#debugger-title').textContent.includes('batch')"
                " && document.querySelector('#run-summary').textContent.includes('completed')",
                timeout=90000,
            )
            page.locator("#batch-case").select_option(index=2)
            page.locator("#tab-outcome").click()
            assert page.locator("#artifact-panel").inner_text().strip()
            for width, height in ((390, 844), (768, 1024), (1440, 1000)):
                page.set_viewport_size({"width": width, "height": height})
                page.evaluate("window.scrollTo(0, 0)")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(
                    path=str(output / f"lab-connected-workspace-{width}.png"), full_page=True
                )
                page.screenshot(path=str(output / f"lab-run-center-{width}.png"))
                page.locator("#debugger").evaluate("el => el.scrollIntoView({block: 'start'})")
                page.screenshot(path=str(output / f"lab-run-outcome-{width}.png"))
            assert not errors, errors
            context.close()
            browser.close()
    finally:
        _stop(process)
    print(
        json.dumps(
            {
                "status": "passed",
                "mode": "offline",
                "real_api_and_worker": True,
                "screenshots": str(output),
            }
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SmokeError as exc:
        print(f"[lab-center-smoke] {exc}", file=sys.stderr)
        raise SystemExit(1)
