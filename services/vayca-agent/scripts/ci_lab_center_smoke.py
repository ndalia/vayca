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
            page.wait_for_function(
                "() => document.querySelector('#page-status').textContent.startsWith('Ready.')"
            )
            page.locator("#execution-mode").select_option("offline")
            page.locator("#plan-message").fill("Plan my trip")
            page.locator("#run-plan").click()
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')",
                timeout=60_000,
            )
            plan_url = page.url
            page.reload()
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')"
            )
            assert page.url == plan_url
            assert page.locator("#artifact-panel").inner_text().strip()
            page.locator("#execution-mode").select_option("offline")
            page.locator("#run-repair").click()
            page.wait_for_function(
                "() => document.querySelector('#debugger-title').textContent"
                ".startsWith('replanning')"
            )
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')",
                timeout=60_000,
            )
            page.reload()
            page.wait_for_function(
                "() => document.querySelector('#run-summary').textContent.includes('completed')"
            )
            page.get_by_role("tab", name="Messages", exact=True).click()
            page.get_by_text("Our train now gets in at 4", exact=False).first.wait_for()
            page.get_by_role("tab", name="Checks", exact=True).click()
            page.get_by_text("Recorded pass", exact=False).first.wait_for()
            assert "Agent checks:" in page.locator("#run-summary").inner_text()
            for width, height in ((390, 844), (768, 1024), (1440, 1000)):
                page.set_viewport_size({"width": width, "height": height})
                page.evaluate("window.scrollTo(0, 0)")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=str(output / f"lab-center-real-{width}.png"), full_page=True)
            page.locator("#logout").click()
            page.wait_for_url(base + "/admin/lab/login")
            page.locator("#email").fill("owner@example.test")
            page.locator("#password").fill("local-test-password-123")
            page.locator("#login-submit").click()
            page.wait_for_url(base + "/admin/lab")
            page.wait_for_function(
                "() => document.querySelectorAll('.lab-table-link').length === 2"
            )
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
