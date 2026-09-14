"""Run the CI-only real-browser Amsterdam Agent Lab regression smoke."""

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


def _browser_smoke(base_url: str, username: str, password: str) -> None:
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SmokeError("Playwright is not installed for the CI browser smoke") from exc

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                http_credentials={"username": username, "password": password}
            )
            try:
                page = context.new_page()
                page.goto(f"{base_url}/admin/lab", wait_until="domcontentloaded")
                for selector in (
                    "#status",
                    "#panel-playground",
                    "#mode",
                    "#message",
                    "#send",
                    "#state",
                    "#transcript",
                    "#runs",
                ):
                    page.locator(selector).wait_for(state="attached")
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
                page.locator("#run-evaluation").click()
                page.wait_for_function(
                    "() => document.querySelector('#status')?.textContent"
                    ".includes('Evaluation finished: passed')",
                    timeout=60_000,
                )
                if page.locator("#evaluation-evidence details").count() == 0:
                    raise SmokeError("Evaluation did not expose its per-turn evidence")
            finally:
                context.close()
                browser.close()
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
        _browser_smoke(base_url, username, environment["ADMIN_PASSWORD"])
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
