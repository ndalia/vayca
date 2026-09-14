"""Run the CI-only real-browser Agent Lab regression smoke."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

SERVICE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PORT = 8765
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


class SmokeError(RuntimeError):
    """A browser smoke prerequisite or assertion failed."""


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SmokeError(f"{name} must be set")
    return value


def _environment() -> tuple[dict[str, str], str, str, int]:
    database_url = _required("TEST_DATABASE_URL")
    username = _required("ADMIN_USERNAME")
    _required("ADMIN_PASSWORD")
    from sqlalchemy.engine import make_url

    try:
        parsed = make_url(database_url)
    except Exception as exc:
        raise SmokeError("TEST_DATABASE_URL is malformed") from exc
    if (
        parsed.get_backend_name() not in {"postgres", "postgresql"}
        or parsed.drivername != "postgresql+psycopg"
        or parsed.host not in LOOPBACK_HOSTS
        or parsed.database != "vayca_test"
        or parsed.query
    ):
        raise SmokeError("browser smoke requires the dedicated loopback vayca_test database")
    try:
        port = int(os.environ.get("CI_LAB_PORT", str(DEFAULT_PORT)))
    except ValueError as exc:
        raise SmokeError("CI_LAB_PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise SmokeError("CI_LAB_PORT must be between 1 and 65535")
    environment = os.environ.copy()
    environment.update(
        {
            "DATABASE_URL": database_url,
            "TEST_DATABASE_URL": database_url,
            "APP_ENV": "test",
            "AGENT_LAB_ENABLED": "true",
            "AGENT_LAB_ONLY": "true",
            "EMBEDDED_INBOX_WORKER": "false",
            "CHECKPOINT_AUTO_SETUP": "false",
            "WEATHER_PROVIDER": "fake",
            "FLIGHT_PROVIDER": "fake",
            "VAYCA_EVAL_CLOUD_ENABLED": "false",
            "VAYCA_EVAL_JUDGE_MODEL": "none",
            "VAYCA_EVAL_COMPARATOR_MODEL": "none",
            "HOST": "127.0.0.1",
            "PORT": str(port),
        }
    )
    source_path = os.pathsep.join((str(SERVICE_ROOT / "src"), str(SERVICE_ROOT)))
    existing_path = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        source_path if not existing_path else os.pathsep.join((source_path, existing_path))
    )
    return environment, database_url, username, port


def _run(command: list[str], environment: dict[str, str]) -> None:
    try:
        subprocess.run(command, cwd=SERVICE_ROOT, env=environment, check=True)
    except subprocess.CalledProcessError as exc:
        raise SmokeError(f"command failed with exit code {exc.returncode}") from None


def _reset_database(database_url: str) -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
            connection.execute(text("GRANT ALL ON SCHEMA public TO public"))
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
    except Exception as exc:
        raise SmokeError("dedicated vayca_test database reset failed") from exc
    finally:
        engine.dispose()


def _prepare_database(database_url: str, environment: dict[str, str]) -> None:
    _reset_database(database_url)
    _run([sys.executable, "scripts/run_migrations.py"], environment)
    _run(
        [
            sys.executable,
            "-c",
            "import asyncio; from vayca_agent.db.checkpoints import setup_checkpoints; "
            "asyncio.run(setup_checkpoints())",
        ],
        environment,
    )


def _wait_for_ready(base_url: str, process: subprocess.Popen[bytes], timeout: float = 90) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SmokeError("run_lab exited before the API became ready")
        try:
            with urlopen(f"{base_url}/ready", timeout=2) as response:  # noqa: S310 - loopback only
                if response.status == 200:
                    return
        except (HTTPError, URLError, TimeoutError, OSError):
            pass
        time.sleep(0.25)
    raise SmokeError("run_lab did not become ready before the browser smoke timeout")


def _stop(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=15)


def _wait_for_state(page, *required: str) -> None:
    page.wait_for_function(
        """(values) => {
          const text = document.querySelector('#state')?.textContent || '';
          return values.every((value) => text.includes(value));
        }""",
        arg=list(required),
        timeout=45_000,
    )


def _send(page, text: str) -> None:
    page.wait_for_function(
        "() => document.querySelector('#send') && !document.querySelector('#send').disabled",
        timeout=30_000,
    )
    page.locator("#message").fill(text)
    page.locator("#send").click()
    page.wait_for_function(
        """() => {
          const status = document.querySelector('#status')?.textContent || '';
          return status.includes('Worker status: completed') &&
            document.querySelector('#send') && !document.querySelector('#send').disabled;
        }""",
        timeout=45_000,
    )


def _browser_smoke(base_url: str, username: str, password: str) -> list[str]:
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SmokeError("Playwright is not installed for the CI browser smoke") from exc

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                http_credentials={"username": username, "password": password},
                viewport={"width": 1440, "height": 1000},
            )
            screenshot_root = os.environ.get("CI_LAB_SCREENSHOT_DIR", "").strip()
            screenshot_dir = (
                Path(screenshot_root).expanduser().resolve() if screenshot_root else None
            )
            screenshot_paths: list[str] = []
            if screenshot_dir:
                screenshot_dir.mkdir(parents=True, exist_ok=True)
            try:
                page = context.new_page()
                evaluation_requests: list[dict[str, object]] = []

                def capture_evaluation_request(request) -> None:
                    if request.method != "POST" or not request.url.endswith(
                        "/v1/admin/lab/evaluations"
                    ):
                        return
                    try:
                        payload = json.loads(request.post_data or "{}")
                    except json.JSONDecodeError as exc:
                        raise SmokeError("Agent Lab evaluation request was not valid JSON") from exc
                    evaluation_requests.append(payload)

                page.on("request", capture_evaluation_request)
                page.goto(f"{base_url}/admin/lab", wait_until="domcontentloaded")
                for selector in (
                    "#status",
                    "#quick-run-evaluation",
                    "#panel-playground",
                    "#panel-evaluations",
                    "#mode",
                    "#message",
                    "#send",
                    "#state",
                    "#transcript",
                    "#runs",
                    "#run-metrics",
                    "#history",
                    "#history-search",
                    "#history-filter",
                    "#history-load-more",
                    "#refresh-history",
                    "#history-status",
                    "details.advanced-controls",
                ):
                    page.locator(selector).wait_for(state="attached")
                page.locator("#panel-evaluations").wait_for(state="visible")
                if (
                    page.get_by_role("tab", name="Evaluations", exact=True).get_attribute(
                        "aria-selected"
                    )
                    != "true"
                ):
                    raise SmokeError("Agent Lab did not open on Evaluations by default")
                advanced = page.locator("details.advanced-controls")
                if advanced.get_attribute("open") is not None:
                    raise SmokeError("Configured evaluation controls are open by default")
                if page.locator("#run-evaluation").is_visible():
                    raise SmokeError(
                        "Configured evaluation action is visible before opening Configure checks"
                    )
                page.locator("a[href='#panel-playground']").click()
                page.locator("#panel-playground").wait_for(state="visible")
                page.wait_for_function(
                    "() => (document.querySelector('#status')?.textContent || '')"
                    ".includes('Ready in mock mode')",
                    timeout=30_000,
                )
                if page.locator("#mode").input_value() != "mock":
                    raise SmokeError("Lab browser session did not remain in mock mode")

                _send(page, "Plan a new trip to Amsterdam")
                _wait_for_state(page, '"pending_question": "dates"')
                _send(page, "October 10-15, 2026")
                _wait_for_state(
                    page,
                    '"trip_created": true',
                    '"destination": "Amsterdam"',
                    '"starts_on": "2026-10-10"',
                    '"ends_on": "2026-10-15"',
                )
                state = json.loads(page.locator("#state").inner_text())
                expected = {
                    "trip_created": True,
                    "destination": "Amsterdam",
                    "starts_on": "2026-10-10",
                    "ends_on": "2026-10-15",
                }
                if any(state.get(key) != value for key, value in expected.items()):
                    raise SmokeError("Amsterdam browser smoke rendered unexpected structured state")
                transcript = page.locator("#transcript").inner_text()
                if "Plan a new trip to Amsterdam" not in transcript:
                    raise SmokeError("Amsterdam browser smoke did not render the user journey")
                if page.locator("#transcript .message.assistant").count() < 2:
                    raise SmokeError("Amsterdam browser smoke did not render both worker responses")
                if page.locator("#runs").inner_text().count("0 model calls") < 2:
                    raise SmokeError("Amsterdam browser smoke made a model call")
                page.get_by_role("tab", name="Evaluations", exact=True).click()
                page.wait_for_function(
                    "() => document.querySelectorAll('#suite-id option').length === 2",
                    timeout=30_000,
                )
                quick = page.locator("#quick-run-evaluation")
                quick.click()
                if not quick.is_disabled():
                    raise SmokeError("Quick evaluation was not disabled immediately after submit")
                page.wait_for_function(
                    "() => (document.querySelector('#status')?.textContent || '')"
                    ".includes('Quick protected regression is running')",
                    timeout=10_000,
                )
                page.wait_for_function(
                    "() => document.querySelector('#status')?.textContent"
                    ".includes('Quick evaluation finished: passed')",
                    timeout=60_000,
                )
                if "evaluation in progress" in page.locator("#history-status").inner_text().lower():
                    raise SmokeError("Quick evaluation left history status in progress")
                if len(evaluation_requests) != 1:
                    raise SmokeError(
                        "Quick evaluation submitted "
                        f"{len(evaluation_requests)} requests instead of one"
                    )
                quick_payload = evaluation_requests[0]
                expected_quick = {
                    "suite_id": "traveler-protected",
                    "mode": "mock",
                    "execution_mode": "mock",
                    "judge_mode": "none",
                    "purpose": "regression",
                }
                if any(quick_payload.get(key) != value for key, value in expected_quick.items()):
                    raise SmokeError(
                        f"Quick evaluation submitted unexpected fields: {quick_payload}"
                    )
                if quick_payload.get("calibration_id") not in (None, ""):
                    raise SmokeError(
                        "Quick evaluation unexpectedly submitted a calibration override"
                    )
                if quick_payload.get("calibration_ok") is True:
                    raise SmokeError("Quick evaluation unexpectedly enabled calibration")
                if not quick_payload.get("case_ids"):
                    raise SmokeError("Quick evaluation did not submit protected suite cases")
                summary = page.locator("#evaluation-summary").inner_text()
                if "execution mock" not in summary or "judge none" not in summary:
                    raise SmokeError("Quick evaluation result did not show mock/none execution")
                rows = page.locator("#history .evaluation-history-item")
                rows.first.wait_for(state="visible")
                history_row_count = rows.count()
                history_id = rows.first.get_attribute("data-evaluation-id")
                if not history_id or "passed" not in rows.first.inner_text().lower():
                    raise SmokeError(
                        "Quick evaluation did not render an actual passed history result"
                    )
                metrics = page.locator("#run-metrics .run-metric")
                metric_count = metrics.count()
                total_count_values = (
                    metrics.first.locator("strong").all_inner_texts() if metric_count else []
                )
                total_label_node = (
                    metrics.first.locator("span").first
                    if metric_count and metrics.first.locator("span").count()
                    else None
                )
                total_count = total_count_values[0].strip() if total_count_values else "<missing>"
                total_label = (
                    (total_label_node.text_content() or "").strip()
                    if total_label_node
                    else "<missing>"
                )
                rendered_total_label = (
                    total_label_node.inner_text().strip() if total_label_node else "<missing>"
                )
                metric_snapshot = metrics.evaluate_all(
                    """(nodes) => nodes.map((node) => ({
                      tag: node.tagName,
                      className: node.className,
                      text: node.innerText,
                      strong: Array.from(node.querySelectorAll('strong')).map(
                        (item) => item.innerText
                      ),
                      spans: Array.from(node.querySelectorAll('span')).map(
                        (item) => item.innerText
                      ),
                    }))"""
                )
                screenshot_path = "disabled (set CI_LAB_SCREENSHOT_DIR)"
                if screenshot_dir:
                    failure_path = screenshot_dir / "vayca-lab-metrics-failure.png"
                    try:
                        page.screenshot(path=str(failure_path), full_page=False)
                        screenshot_path = str(failure_path)
                    except Exception as exc:
                        screenshot_path = f"capture failed: {exc}"
                diagnostics = (
                    f"metrics.count={metric_count}; total_count={total_count!r}; "
                    f"total_label={total_label!r}; rendered_total_label={rendered_total_label!r}; "
                    f"history_row_count={history_row_count}; "
                    f"metrics={json.dumps(metric_snapshot, sort_keys=True)}; "
                    f"screenshot={screenshot_path}"
                )
                if metric_count < 6:
                    raise SmokeError(f"Run metrics rendered fewer than six metrics: {diagnostics}")
                if total_count != str(history_row_count) or total_label != "Saved results":
                    raise SmokeError(f"Run metrics total did not match loaded rows: {diagnostics}")

                page.locator("#history-search").fill("no-such-agent-lab-result")
                page.wait_for_function(
                    "() => document.querySelectorAll("
                    "'#history .evaluation-history-item').length === 0"
                    " && (document.querySelector('#history')?.textContent || '')"
                    ".includes('No history matches')",
                    timeout=10_000,
                )
                page.locator("#history-search").fill("")
                page.locator("#history-filter").select_option("passed")
                page.locator("#history .evaluation-history-item").first.wait_for(state="visible")
                page.locator("#history-filter").select_option("all")
                page.locator("#history .evaluation-history-item").first.wait_for(state="visible")
                page.locator("#history .evaluation-history-item").first.get_by_role(
                    "button", name="Open result", exact=True
                ).click()
                page.locator("#evaluation-evidence .evaluation-case").first.wait_for(
                    state="visible"
                )
                evidence = page.locator("#evaluation-evidence").inner_text()
                if "Hard checks" not in evidence or "observation" not in evidence:
                    raise SmokeError("Opening a history result did not expose actual evidence")
                if history_id not in page.locator("#evaluation-evidence").inner_html():
                    raise SmokeError(
                        "Opened evaluation evidence was not tied to the selected result"
                    )

                page.reload(wait_until="domcontentloaded")
                page.locator("#panel-evaluations").wait_for(state="visible")
                page.locator("#history .evaluation-history-item").first.wait_for(state="visible")
                if (
                    page.locator("#history .evaluation-history-item").first.get_attribute(
                        "data-evaluation-id"
                    )
                    != history_id
                ):
                    raise SmokeError("Reload did not preserve durable synthetic session history")
                advanced = page.locator("details.advanced-controls")
                if advanced.get_attribute("open") is not None:
                    raise SmokeError("Configure checks reopened unexpectedly after reload")
                advanced.locator("summary").click()
                configured = page.locator("#run-evaluation")
                configured.wait_for(state="visible")
                if configured.inner_text().strip() != "Run configured checks":
                    raise SmokeError("Configured evaluation action has the wrong label")
                configured.click()
                if configured.is_disabled() is False:
                    raise SmokeError("Configured evaluation was not disabled during submission")
                page.wait_for_function(
                    "() => document.querySelector('#status')?.textContent"
                    ".includes('Evaluation finished: passed')",
                    timeout=60_000,
                )
                if "evaluation in progress" in page.locator("#history-status").inner_text().lower():
                    raise SmokeError("Configured evaluation left history status in progress")
                if len(evaluation_requests) != 2:
                    raise SmokeError(
                        "Configured evaluation did not submit exactly one additional request"
                    )
                if page.locator("#evaluation-evidence details").count() == 0:
                    raise SmokeError("Evaluation did not expose its per-turn evidence")
                if screenshot_dir:
                    page.locator("#evaluation-evidence").screenshot(
                        path=str(screenshot_dir / "vayca-lab-evaluation-evidence.png")
                    )
                    if advanced.get_attribute("open") is not None:
                        advanced.locator("summary").click()
                    page.keyboard.press("Home")
                    page.wait_for_function("() => window.scrollY === 0")
                    page.screenshot(
                        path=str(screenshot_dir / "vayca-lab-desktop-1440x1000.png"),
                        full_page=False,
                    )
                    screenshot_paths.extend(
                        [
                            str(screenshot_dir / "vayca-lab-evaluation-evidence.png"),
                            str(screenshot_dir / "vayca-lab-desktop-1440x1000.png"),
                        ]
                    )
                    mobile_context = browser.new_context(
                        http_credentials={"username": username, "password": password},
                        storage_state=context.storage_state(),
                        viewport={"width": 390, "height": 844},
                    )
                    try:
                        mobile_page = mobile_context.new_page()
                        mobile_page.goto(f"{base_url}/admin/lab", wait_until="domcontentloaded")
                        mobile_page.locator("#panel-evaluations").wait_for(state="visible")
                        mobile_page.locator("#history .evaluation-history-item").first.wait_for(
                            state="visible"
                        )
                        mobile_page.keyboard.press("Home")
                        mobile_page.wait_for_function("() => window.scrollY === 0")
                        viewport = mobile_page.evaluate(
                            """() => {
                              const quick = document.querySelector('#quick-run-evaluation');
                              const rect = quick?.getBoundingClientRect();
                              return {
                                innerWidth: window.innerWidth,
                                scrollWidth: document.documentElement.scrollWidth,
                                quickTop: rect?.top ?? -1,
                                quickBottom: rect?.bottom ?? -1,
                              };
                            }"""
                        )
                        if viewport["scrollWidth"] > viewport["innerWidth"]:
                            raise SmokeError("Mobile Agent Lab viewport has horizontal overflow")
                        if viewport["quickTop"] < 0 or viewport["quickBottom"] > 844:
                            raise SmokeError(
                                "Quick evaluation button is outside the mobile viewport"
                            )
                        mobile_page.screenshot(
                            path=str(screenshot_dir / "vayca-lab-phone-390x844.png"),
                            full_page=False,
                        )
                        screenshot_paths.append(str(screenshot_dir / "vayca-lab-phone-390x844.png"))
                    finally:
                        mobile_context.close()
            finally:
                context.close()
                browser.close()
            return screenshot_paths
    except PlaywrightTimeoutError as exc:
        raise SmokeError("Amsterdam browser smoke timed out") from exc


def main() -> int:
    environment, database_url, username, port = _environment()
    _run([sys.executable, "scripts/run_lab.py", "--check-dom"], environment)
    _prepare_database(database_url, environment)
    base_url = f"http://127.0.0.1:{port}"
    lab = subprocess.Popen(
        [
            sys.executable,
            "scripts/run_lab.py",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--ready-timeout",
            "60",
        ],
        cwd=SERVICE_ROOT,
        env=environment,
        start_new_session=True,
    )
    try:
        _wait_for_ready(base_url, lab)
        screenshot_paths = _browser_smoke(
            base_url,
            username,
            environment["ADMIN_PASSWORD"],
        )
    finally:
        _stop(lab)
    print(
        json.dumps(
            {
                "status": "passed",
                "smoke": "amsterdam-real-browser",
                "mode": "mock",
                "destination": "Amsterdam",
                "model_calls": 0,
                "delivery": "private-api",
                "screenshots": screenshot_paths,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SmokeError as exc:
        print(f"[browser-smoke] {exc}", file=sys.stderr)
        raise SystemExit(1)
