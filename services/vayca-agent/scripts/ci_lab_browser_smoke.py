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
                    evaluation_requests.append(json.loads(request.post_data or "{}"))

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
                    "#command-dialog",
                    "#evidence-dialog",
                ):
                    page.locator(selector).wait_for(state="attached")
                page.locator("#panel-overview").wait_for(state="visible")
                if page.locator("#panel-evaluations").is_visible():
                    raise SmokeError("Agent Lab did not start on Overview")
                if page.locator("#run-config").get_attribute("open") is not None:
                    raise SmokeError("Configured evaluation controls are open by default")
                page.locator("#command-trigger").click()
                page.locator("#command-dialog").wait_for(state="visible")
                page.keyboard.press("Escape")
                if page.locator("#command-dialog").is_visible():
                    raise SmokeError("Command dialog did not close with Escape")

                page.locator("a[href='#panel-playground']").click()
                page.locator("#panel-playground").wait_for(state="visible")
                page.wait_for_function(
                    "() => (document.querySelector('#status')?.textContent || '')"
                    ".includes('Ready in mock mode')",
                    timeout=30_000,
                )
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
                structured_state = json.loads(page.locator("#state").text_content() or "{}")
                for key, value in {
                    "trip_created": True,
                    "destination": "Amsterdam",
                    "starts_on": "2026-10-10",
                    "ends_on": "2026-10-15",
                }.items():
                    if structured_state.get(key) != value:
                        raise SmokeError(
                            "Amsterdam browser smoke rendered unexpected structured state"
                        )
                if "Plan a new trip to Amsterdam" not in page.locator("#transcript").inner_text():
                    raise SmokeError("Amsterdam browser smoke did not render the user journey")
                if page.locator("#transcript .lab-message-assistant").count() < 2:
                    raise SmokeError("Amsterdam browser smoke did not render both worker responses")
                if page.locator("#runs").inner_text().count("0 ms") < 2:
                    raise SmokeError(
                        "Amsterdam browser smoke did not render observable runtime steps"
                    )

                page.locator("a[data-view='runs']").first.click()
                page.locator("#panel-evaluations").wait_for(state="visible")
                page.wait_for_function(
                    "() => document.querySelectorAll('#suite-id option').length === 2",
                    timeout=30_000,
                )
                quick = page.locator("#runs-run-suite")
                quick.click()
                if not quick.is_disabled():
                    raise SmokeError("Protected evaluation was not disabled during submission")
                page.locator("#run-debugger").wait_for(state="visible", timeout=60_000)
                page.locator("#debug-back").click()
                page.locator("#panel-evaluations").wait_for(state="visible")
                page.locator("#history .lab-history-item").first.wait_for(
                    state="visible", timeout=60_000
                )
                if len(evaluation_requests) != 1:
                    raise SmokeError(
                        f"Protected evaluation submitted {len(evaluation_requests)} requests"
                    )
                quick_payload = evaluation_requests[0]
                for key, value in {
                    "suite_id": "traveler-protected",
                    "mode": "mock",
                    "execution_mode": "mock",
                    "judge_mode": "none",
                    "purpose": "regression",
                }.items():
                    if quick_payload.get(key) != value:
                        raise SmokeError(
                            f"Protected evaluation submitted unexpected fields: {quick_payload}"
                        )
                if quick_payload.get("calibration_ok") is True or not quick_payload.get("case_ids"):
                    raise SmokeError(
                        "Protected evaluation submitted unsafe calibration or no cases"
                    )
                history_row = page.locator("#history .lab-history-item").first
                history_id = history_row.get_attribute("data-evaluation-id")
                if not history_id:
                    raise SmokeError("Evaluation history row had no persisted identifier")
                if page.locator("#run-metrics .lab-run-metric").count() != 4:
                    raise SmokeError("Run metrics did not match the new workspace contract")

                page.locator("#history-search").fill("no-such-agent-lab-result")
                page.wait_for_function(
                    "() => document.querySelectorAll('#history .lab-history-item').length === 0",
                    timeout=10_000,
                )
                page.locator("#history-search").fill("")
                page.locator("#history .lab-history-item").first.wait_for(state="visible")
                result_text = history_row.inner_text().lower()
                filter_value = (
                    "passed"
                    if "passed" in result_text
                    else "failed"
                    if "failed" in result_text
                    else "unknown"
                )
                page.locator("#history-filter").select_option(filter_value)
                page.locator("#history .lab-history-item").first.wait_for(state="visible")
                page.locator("#history-filter").select_option("all")
                history_row.locator("button").click()
                page.locator("#run-debugger").wait_for(state="visible")
                page.locator("#debug-events").locator("button").first.wait_for(state="visible")
                page.locator("#debug-checks").locator("button").first.click()
                page.locator("#evidence-dialog").wait_for(state="visible")
                if not page.locator("#evidence-dialog-body").inner_text():
                    raise SmokeError("Evidence dialog did not expose persisted check evidence")
                page.keyboard.press("Escape")
                if page.locator("#evidence-dialog").is_visible():
                    raise SmokeError("Evidence dialog did not close with Escape")
                page.locator("#debug-save-regression").click()
                page.locator("#regression-dialog").wait_for(state="visible")
                page.locator("#reviewed").check()
                page.locator("#export").click()
                page.locator("#regression-dialog").wait_for(state="hidden")
                if page.locator("#improvement-candidates .lab-candidate-row").count() < 1:
                    raise SmokeError("Regression draft did not appear in the review queue")

                page.locator("#debug-back").click()
                page.locator("#panel-evaluations").wait_for(state="visible")
                advanced = page.locator("#run-config")
                advanced.locator("summary").first.click()
                page.locator("#run-evaluation").click()
                if not page.locator("#run-evaluation").is_disabled():
                    raise SmokeError("Configured evaluation was not disabled during submission")
                page.locator("#run-debugger").wait_for(state="visible", timeout=60_000)
                if len(evaluation_requests) != 2:
                    raise SmokeError("Configured evaluation did not submit one additional request")

                if screenshot_dir:
                    page.locator("#run-debugger").screenshot(
                        path=str(screenshot_dir / "vayca-lab-run-debugger.png")
                    )
                    page.screenshot(
                        path=str(screenshot_dir / "vayca-lab-desktop-1440x1000.png"),
                        full_page=False,
                    )
                    screenshot_paths.extend(
                        [
                            str(screenshot_dir / "vayca-lab-run-debugger.png"),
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
                        mobile_page.locator("#panel-overview").wait_for(state="visible")
                        mobile_page.locator("#quick-run-evaluation").wait_for(state="visible")
                        viewport = mobile_page.evaluate(
                            """() => {
                              const button = document.querySelector('#quick-run-evaluation');
                              const rect = button?.getBoundingClientRect();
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
                                "Mobile protected-evaluation button is outside the viewport"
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
        raise SmokeError("Agent Lab browser smoke timed out") from exc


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
        screenshot_paths = _browser_smoke(base_url, username, environment["ADMIN_PASSWORD"])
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
