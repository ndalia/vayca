"""Start and supervise the local Agent Lab API and its synthetic worker.

This launcher is intentionally a supervisor, not a migration tool. Run the
application and checkpoint migrations explicitly before starting it.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from uuid import UUID

SERVICE_ROOT = Path(__file__).resolve().parents[1]
LAB_TENANT_ID = UUID("00000000-0000-0000-0000-00000000a001")


class LabLaunchError(RuntimeError):
    """A safe-to-display launcher failure."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=None, help="Local bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Local API port (default: 8000)")
    parser.add_argument(
        "--ready-timeout",
        type=float,
        default=30.0,
        help="Seconds to wait for each readiness probe (default: 30)",
    )
    parser.add_argument(
        "--check-dom",
        action="store_true",
        help="Run the static Lab DOM contract check and exit",
    )
    return parser.parse_args()


def configure_environment(args: argparse.Namespace) -> tuple[dict[str, str], str, int]:
    environment = os.environ.copy()
    host = args.host or "127.0.0.1"
    try:
        port = args.port or int(environment.get("PORT", "8000"))
    except ValueError as exc:
        raise LabLaunchError("PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise LabLaunchError("PORT must be between 1 and 65535")
    if args.ready_timeout <= 0:
        raise LabLaunchError("--ready-timeout must be positive")

    environment.update(
        {
            "HOST": host,
            "PORT": str(port),
            "AGENT_LAB_ENABLED": "true",
            "AGENT_LAB_ONLY": "true",
            "EMBEDDED_INBOX_WORKER": "false",
            "CHECKPOINT_AUTO_SETUP": "false",
        }
    )
    source_path = os.pathsep.join((str(SERVICE_ROOT / "src"), str(SERVICE_ROOT)))
    existing_path = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        source_path if not existing_path else os.pathsep.join((source_path, existing_path))
    )
    return environment, host, port


def apply_parent_environment(environment: dict[str, str]) -> None:
    """Apply launcher-owned settings before constructing the parent's Settings object."""

    for name in (
        "HOST",
        "PORT",
        "AGENT_LAB_ENABLED",
        "AGENT_LAB_ONLY",
        "EMBEDDED_INBOX_WORKER",
        "CHECKPOINT_AUTO_SETUP",
        "PYTHONPATH",
    ):
        os.environ[name] = environment[name]


def check_dom_contract() -> int:
    """Ensure every static ``$('id')`` binding has a matching HTML element."""

    html = (SERVICE_ROOT / "src" / "vayca_agent" / "static" / "lab" / "index.html").read_text(
        encoding="utf-8"
    )
    script = (SERVICE_ROOT / "src" / "vayca_agent" / "static" / "lab" / "app.js").read_text(
        encoding="utf-8"
    )
    html_ids = set(re.findall(r'\bid="([^"]+)"', html))
    bindings = set(re.findall(r"\$\(['\"]([^'\"]+)['\"]\)", script))
    missing = sorted(bindings - html_ids)
    if not re.search(r'<a[^>]+href="#panel-playground"', html):
        missing.append('a[href="#panel-playground"]')
    if missing:
        raise LabLaunchError(f"Lab DOM contract is missing element IDs: {', '.join(missing)}")
    return len(bindings)


def _secret_configured(value: object) -> bool:
    if value is None:
        return False
    getter = getattr(value, "get_secret_value", None)
    if callable(getter):
        value = getter()
    return bool(str(value).strip())


def validate_config(settings: object) -> None:
    if not str(getattr(settings, "database_url", "")).strip():
        raise LabLaunchError("DATABASE_URL is required")
    if not str(getattr(settings, "admin_username", "") or "").strip():
        raise LabLaunchError("ADMIN_USERNAME is required for the local operator tool")
    if not _secret_configured(getattr(settings, "admin_password", None)):
        raise LabLaunchError("ADMIN_PASSWORD is required for the local operator tool")
    if not getattr(settings, "agent_lab_enabled", False):
        raise LabLaunchError("Agent Lab must be enabled")
    if not getattr(settings, "agent_lab_only", False):
        raise LabLaunchError("Agent Lab launcher requires synthetic-only mode")
    if getattr(settings, "embedded_inbox_worker", False):
        raise LabLaunchError("The launcher owns the synthetic worker; disable embedded worker mode")
    if getattr(settings, "checkpoint_auto_setup", True):
        raise LabLaunchError("Checkpoint auto-setup must be disabled for the launcher")


def print_config(settings: object, host: str, port: int) -> None:
    cloud = "enabled" if getattr(settings, "eval_cloud_enabled", False) else "disabled"
    print(f"[lab] host={host} port={port} synthetic_only=enabled")
    print(
        "[lab] database=configured admin_auth=configured "
        f"cloud_evaluation={cloud} checkpoint_auto_setup=disabled"
    )
    print("[lab] no credentials or connection strings are printed")
    if host not in {"127.0.0.1", "localhost", "::1"}:
        print(
            "[lab] WARNING: non-loopback bind exposes the Basic Auth-protected operator UI; "
            "use a trusted private network"
        )


def verify_schema() -> None:
    """Run the existing read-only schema gate; never migrate or create tables."""

    sys.path.insert(0, str(SERVICE_ROOT))
    try:
        import asyncio

        from scripts.check_schema import run as check_schema

        asyncio.run(check_schema())
    except Exception as exc:
        raise LabLaunchError(
            "Database is not at the current Alembic head or checkpoint schema is missing; "
            "run the documented migrations and checkpoint setup explicitly."
        ) from exc


def start_process(command: list[str], environment: dict[str, str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        command,
        cwd=SERVICE_ROOT,
        env=environment,
        start_new_session=True,
    )


def wait_for(url: str, process: subprocess.Popen[bytes], timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise LabLaunchError(f"{label} exited before readiness")
        try:
            with urlopen(url, timeout=2) as response:  # noqa: S310 - local URL from launcher args
                if 200 <= response.status < 300:
                    return
        except (HTTPError, URLError, TimeoutError, OSError):
            pass
        time.sleep(0.25)
    raise LabLaunchError(f"{label} did not become ready within {timeout:g} seconds")


def stop_process(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run() -> int:
    args = parse_args()
    binding_count = check_dom_contract()
    if args.check_dom:
        print(f"[lab] DOM contract: {binding_count} bindings resolved")
        return 0
    environment, host, port = configure_environment(args)
    apply_parent_environment(environment)
    sys.path[:0] = [str(SERVICE_ROOT / "src"), str(SERVICE_ROOT)]
    from vayca_agent.config import get_settings

    try:
        settings = get_settings()
    except Exception as exc:
        raise LabLaunchError("Agent Lab configuration is invalid") from exc
    validate_config(settings)
    print_config(settings, host, port)
    print("[lab] checking migrated application and checkpoint schema")
    verify_schema()

    probe_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    base_url = f"http://{probe_host}:{port}"
    api: subprocess.Popen[bytes] | None = None
    worker: subprocess.Popen[bytes] | None = None
    stopping = False

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        api = start_process([sys.executable, "scripts/run_api.py"], environment)
        wait_for(f"{base_url}/health", api, args.ready_timeout, "API")
        worker = start_process(
            [sys.executable, "scripts/run_inbox_worker.py", "--tenant-id", str(LAB_TENANT_ID)],
            environment,
        )
        wait_for(f"{base_url}/ready", api, args.ready_timeout, "Agent Lab")
        print(f"[lab] ready: {base_url}/admin/lab")
        print("[lab] press Ctrl-C to stop API and synthetic worker")
        while not stopping:
            if api.poll() is not None:
                raise LabLaunchError("API exited; stopping synthetic worker")
            if worker.poll() is not None:
                raise LabLaunchError("Synthetic worker exited; stopping API")
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop_process(worker)
        stop_process(api)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except LabLaunchError as exc:
        print(f"[lab] not started: {exc}", file=sys.stderr)
        raise SystemExit(1)
