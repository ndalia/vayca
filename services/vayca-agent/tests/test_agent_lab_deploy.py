"""Hosted Agent Lab deployment is inspectable without calling gcloud."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROJECT = "project-d7d262e6-00ab-4204-b27"
IMAGE = f"us-west1-docker.pkg.dev/{PROJECT}/vayca/agent@sha256:" + "a" * 64


def test_hosted_lab_deploy_uses_lab_accounts_scale_to_zero_and_manual(tmp_path):
    executable = tmp_path / "gcloud"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "with open(os.environ['COMMAND_LOG'], 'a') as file:\n"
        "    file.write(json.dumps(sys.argv[1:]) + '\\n')\n"
    )
    executable.chmod(0o700)
    log = tmp_path / "commands.jsonl"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.defpath}",
        "PROJECT_ID": PROJECT,
        "IMAGE": IMAGE,
        "AGENT_LAB_OWNER_EMAIL": "owner@example.test",
        "SOURCE_SHA": "b" * 40,
        "PROJECT_NUMBER": "1040240521852",
        "COMMAND_LOG": str(log),
    }

    result = subprocess.run(
        ["sh", str(ROOT / "infra/cloud-run/deploy-agent-lab.sh")],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    service = next(command for command in commands if command[:2] == ["run", "deploy"])
    job = next(command for command in commands if command[:3] == ["run", "jobs", "deploy"])
    assert "--min=0" in service
    assert "--max=1" in service
    assert "--cpu-throttling" in service
    assert "--no-traffic" in service
    assert "--tag=candidate" in service
    assert f"--service-account=vayca-agent@{PROJECT}.iam.gserviceaccount.com" in service
    assert f"--service-account=vayca-agent@{PROJECT}.iam.gserviceaccount.com" in job
    assert "--allow-unauthenticated" not in service
    assert "--no-allow-unauthenticated" not in service
    assert "--iap" not in service
    assert "--no-iap" not in service
    service_env = next(value for value in service if value.startswith("--set-env-vars="))
    job_env = next(value for value in job if value.startswith("--set-env-vars="))
    assert "AGENT_LAB_ONLY=true" in service_env
    assert "AGENT_LAB_ACCOUNTS_ENABLED=true" in service_env
    assert "AGENT_LAB_ACCOUNTS_ENABLED=true" in job_env
    assert "AGENT_LAB_OWNER_EMAIL=owner@example.test" in service_env
    assert "AGENT_LAB_BASE_URL=https://vayca-agent-lab-ff36xert4q-uw.a.run.app" in service_env
    assert "VAYCA_RELEASE_COMMIT=" + "b" * 40 in service_env
    assert "--task-timeout=900s" in job
    assert "--max-retries=0" in job
    assert "AGENT_LAB_WORKER_JOB_NAME=vayca-agent-lab-worker" in service_env
    assert "VAYCA_MODEL_FAST=openai:gpt-4o-mini" in service_env
    assert "VAYCA_MODEL_FAST=openai:gpt-4o-mini" in job_env
    assert "VAYCA_EVAL_CLOUD_ENABLED=true" in service_env
    assert "VAYCA_EVAL_JUDGE_MODEL=openai:gpt-5.6-luna" in service_env
    assert "VAYCA_EVAL_COMPARATOR_MODEL=openai:gpt-5.6-luna" in service_env
    assert all("WHATSAPP" not in value for value in service + job)
    assert not any(
        command[:3]
        in (
            ["run", "jobs", "add-iam-policy-binding"],
            ["run", "services", "add-iam-policy-binding"],
        )
        for command in commands
    )
