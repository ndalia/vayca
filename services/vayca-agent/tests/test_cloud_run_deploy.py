"""Deployment ordering checks using a fake gcloud, never real cloud mutations."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "project-d7d262e6-00ab-4204-b27"
TENANT = "11111111-1111-1111-1111-111111111111"
USER = "22222222-2222-2222-2222-222222222222"


@pytest.mark.parametrize(
    "initial,failed,sync_enabled,sync_dry_run",
    [
        (False, False, False, True),
        (True, False, False, True),
        (False, True, False, True),
        (False, False, False, False),
        (False, False, True, True),
        (False, False, True, False),
    ],
)
def test_schema_gate_before_deploy_and_existing_traffic_preserved(
    tmp_path, initial, failed, sync_enabled, sync_dry_run
):
    executable = tmp_path / "gcloud"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json,os,sys\n"
        "with open(os.environ['COMMAND_LOG'],'a') as f: f.write(json.dumps(sys.argv[1:])+'\\n')\n"
        "if sys.argv[1:4]==['run','jobs','execute'] and os.environ['FAIL']=='1': sys.exit(42)\n"
    )
    executable.chmod(0o700)
    log = tmp_path / "commands.jsonl"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.defpath}",
        "PROJECT_ID": PROJECT,
        "IMAGE": f"us-west1-docker.pkg.dev/{PROJECT}/vayca/agent@sha256:" + "a" * 64,
        "WHATSAPP_TENANT_ID": TENANT,
        "WHATSAPP_USER_ID": USER,
        "INITIAL_DEPLOY": str(int(initial)),
        "FAIL": str(int(failed)),
        "FAILURE_ISSUE_SYNC_ENABLED": str(sync_enabled).lower(),
        "FAILURE_ISSUE_SYNC_DRY_RUN": str(sync_dry_run).lower(),
        "COMMAND_LOG": str(log),
    }
    result = subprocess.run(["sh", str(ROOT / "infra/cloud-run/deploy.sh")], env=env)
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    assert result.returncode == (42 if failed else 0)
    assert commands[0][:3] == ["run", "jobs", "deploy"]
    assert commands[1][:3] == ["run", "jobs", "execute"]
    if failed:
        assert len(commands) == 2
    else:
        deploy_index = 2
        if initial:
            assert len(commands) == 3
        else:
            cleanup = commands[2]
            assert cleanup[:3] == ["run", "services", "update"]
            assert (
                "--remove-secrets=WHATSAPP_TENANT_ID,WHATSAPP_USER_ID,FAILURE_GITHUB_INSTALLATION_TOKEN"
                in cleanup
            )
            assert "--no-traffic" in cleanup
            deploy_index = 3
        deploy = commands[deploy_index]
        assert deploy[:2] == ["run", "deploy"]
        assert ("--no-traffic" in deploy) is not initial
        assert ("--no-allow-unauthenticated" in deploy) is initial
        assert "--no-cpu-throttling" in deploy
        assert "--max=1" in deploy
        assert all("run_migrations.py" not in argument for argument in deploy)
        env_arg = next(argument for argument in deploy if argument.startswith("--set-env-vars="))
        assert f"WHATSAPP_TENANT_ID={TENANT}" in env_arg
        assert f"WHATSAPP_USER_ID={USER}" in env_arg
        assert "--remove-secrets=WHATSAPP_TENANT_ID,WHATSAPP_USER_ID" not in deploy
        secrets_arg = next(
            argument for argument in deploy if argument.startswith("--update-secrets=")
        )
        assert not any(argument.startswith("--set-secrets=") for argument in deploy)
        assert "WHATSAPP_TENANT_ID=" not in secrets_arg
        assert "WHATSAPP_USER_ID=" not in secrets_arg
        assert "GOOGLE_PLACES_API_KEY=vayca-google-places-api-key:1" in secrets_arg
        assert "GOOGLE_MAPS_EMBED_API_KEY=vayca-google-places-api-key:1" in secrets_arg
        assert (
            "FAILURE_GITHUB_INSTALLATION_TOKEN=vayca-failure-github-installation-token:1"
            in secrets_arg
        ) is (sync_enabled and not sync_dry_run)
        assert ("--remove-secrets=FAILURE_GITHUB_INSTALLATION_TOKEN" in deploy) is (
            not initial and not (sync_enabled and not sync_dry_run)
        )
        assert "INTERNAL_PRINCIPAL_SECRET=vayca-internal-principal-secret:1" in secrets_arg
        assert "ADMIN_USERNAME=vayca-admin-username:1" in secrets_arg
        assert "ADMIN_PASSWORD=vayca-admin-password:1" in secrets_arg
        assert "ATTACHMENT_ALLOWED_HOSTS=localhost" in env_arg
        assert "RECOMMENDATION_PROVIDER=google_places" in env_arg
        assert "RECOMMENDATION_PROVIDER_CALL_BUDGET=10" in env_arg
        assert f"FAILURE_ISSUE_SYNC_ENABLED={str(sync_enabled).lower()}" in env_arg
        assert f"FAILURE_ISSUE_SYNC_DRY_RUN={str(sync_dry_run).lower()}" in env_arg


def test_deploy_requires_server_owned_whatsapp_scope(tmp_path):
    executable = tmp_path / "gcloud"
    executable.write_text(f"#!{sys.executable}\nraise SystemExit(99)\n")
    executable.chmod(0o700)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.defpath}",
        "PROJECT_ID": PROJECT,
        "IMAGE": f"us-west1-docker.pkg.dev/{PROJECT}/vayca/agent@sha256:" + "a" * 64,
    }
    result = subprocess.run(
        ["sh", str(ROOT / "infra/cloud-run/deploy.sh")],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "WHATSAPP_TENANT_ID" in result.stderr
