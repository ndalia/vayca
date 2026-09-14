"""Execute the real secret loader with dummy data; never start a live process."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SERVICE = Path(__file__).resolve().parents[1]
ROOT = SERVICE.parents[1]
BASE = ROOT / "infra/kubernetes/base"


@pytest.mark.parametrize(
    "manifest,expected",
    [
        (
            "agent-deployment.yaml",
            ["python", "scripts/run_api.py"],
        ),
        ("monitor-deployment.yaml", ["python", "scripts/run_monitor_worker.py"]),
        ("migration-job.yaml", ["python", "scripts/run_migrations.py"]),
    ],
)
def test_deployed_command_keeps_secret_entrypoint(tmp_path, manifest, expected):
    pod = yaml.safe_load((BASE / manifest).read_text())["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert "command" not in container, "Kubernetes command overrides the image secret loader"
    dockerfile = (SERVICE / "Dockerfile").read_text()
    entrypoint = json.loads(re.search(r"^ENTRYPOINT (.+)$", dockerfile, re.M)[1])
    command = container.get("args") or json.loads(re.search(r"^CMD (.+)$", dockerfile, re.M)[1])
    assert entrypoint == ["/app/docker/entrypoint.sh"] and command == expected
    provider_name = pod["volumes"][0]["csi"]["volumeAttributes"]["secretProviderClass"]
    providers = [
        yaml.safe_load(path.read_text()) for path in BASE.glob("*secret-provider-class.yaml")
    ]
    provider = next(row for row in providers if row["metadata"]["name"] == provider_name)
    mounted = yaml.safe_load(provider["spec"]["parameters"]["secrets"])
    paths = {item["path"] for item in mounted}
    if provider_name == "vk-agent-secrets":
        assert "internal-api-key" in paths
        assert (
            '"vk-internal-api-key"'
            in (ROOT / "infra/terraform/environments/sandbox/variables.tf").read_text()
        )
    else:
        assert "internal-api-key" not in paths  # The monitor does not need private API authority.
    script = SERVICE / "docker/entrypoint.sh"
    mapping = {
        filename: name
        for name, filename in re.findall(
            r"^load_secret ([A-Z_]+) ([a-z-]+)$", script.read_text(), re.M
        )
    }
    values = {}
    for index, item in enumerate(mounted):
        name = mapping[item["path"]]
        values[name] = f"dummy value {index} = ! $ literal"
        (tmp_path / item["path"]).write_text(values[name] + "\n")
    env = {
        "PATH": os.defpath,
        "VAYCA_SECRET_DIR": str(tmp_path),
        **{name: "fallback" for name in mapping.values()},
    }
    probe = (
        "import json, os, sys; expected=json.loads(sys.argv[1]); "
        "sys.exit(0 if all(os.environ.get(k)==v for k,v in expected.items()) "
        "and sys.argv[2:]==json.loads(os.environ['EXPECTED_COMMAND']) else 73)"
    )
    env["EXPECTED_COMMAND"] = json.dumps(command)
    result = subprocess.run(
        [str(script), sys.executable, "-c", probe, json.dumps(values), *command],
        env=env,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 0
    assert result.stdout == result.stderr == b""


def test_secret_entrypoint_preserves_env_fallback_and_exit_code(tmp_path):
    env = {"PATH": os.defpath, "VAYCA_SECRET_DIR": str(tmp_path), "DATABASE_URL": "dummy-fallback"}
    result = subprocess.run(
        [
            str(SERVICE / "docker/entrypoint.sh"),
            sys.executable,
            "-c",
            "import os, sys; sys.exit(37 if os.environ['DATABASE_URL']=='dummy-fallback' else 73)",
        ],
        env=env,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 37 and result.stdout == result.stderr == b""


def test_ci_jobs_require_database_editor_and_secret_checks():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    agent = workflow["jobs"]["agent"]
    assert agent["env"]["APP_ENV"] == "test"
    assert "/vayca_test" in agent["env"]["TEST_DATABASE_URL"]
    assert agent["services"]["postgres"]["env"]["POSTGRES_DB"] == "vayca_test"
    for job_name in ("agent", "secrets"):
        job = workflow["jobs"][job_name]
        assert not job.get("continue-on-error")
        assert all(not step.get("continue-on-error") for step in job["steps"])
    commands = [step.get("run") for step in agent["steps"]]
    assert "sh ../../tools/check-ci.sh agent" in commands
    shared_gate = (ROOT / "tools/check-ci.sh").read_text()
    assert "uv sync --frozen --python 3.12" in shared_gate
    assert "export UV_PYTHON=3.12" in shared_gate
    assert "uv run --frozen ruff check src tests scripts evals" in shared_gate
    assert "uv run --frozen ruff format --check src tests scripts evals" in shared_gate
    assert (
        "uv run --frozen pytest -q tests/integration/test_traveler_harness.py --tb=short"
        in shared_gate
    )
    assert (
        "sudo apt-get update && sudo apt-get install -y postgresql-client gettext-base" in commands
    )
    assert "uv run --frozen pytest -q --tb=short" in shared_gate
    assert "node --test tests/editor_navigation.test.cjs" in shared_gate
    scan = workflow["jobs"]["secrets"]["steps"][-1]
    assert scan["uses"] == "gitleaks/gitleaks-action@v3"
    assert scan["env"]["GITLEAKS_ENABLE_COMMENTS"] == "false"
    assert scan["env"]["GITLEAKS_ENABLE_UPLOAD_ARTIFACT"] == "false"


def test_ci_refuses_missing_database():
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=SERVICE,
        env={"PATH": os.defpath, "CI": "true", "APP_ENV": "test"},
        capture_output=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert b"CI requires TEST_DATABASE_URL" in result.stderr


def test_agent_dockerfile_copies_evals_into_builder_and_runtime():
    dockerfile = (SERVICE / "Dockerfile").read_text()
    assert "COPY services/vayca-agent/evals ./evals" in dockerfile
    assert "COPY --from=builder --chown=vayca:vayca /app/evals /app/evals" in dockerfile
