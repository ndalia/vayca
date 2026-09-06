"""Exercise the deployment shell with a fake kubectl; never contact a cluster."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "infra/kubernetes/deploy.sh"


def _environment(tmp_path, failure=""):
    envsubst = shutil.which("envsubst")
    assert envsubst, "gettext/envsubst is required for the deployment release gate"
    binary = tmp_path / "kubectl"
    binary.write_text(
        f"#!{sys.executable}\n"
        + """
import json, os, sys
args = sys.argv[1:]
if args[0] == "apply":
    stage = args[-1].split("=")[-1]
elif "delete" in args:
    stage = "delete"
elif "wait" in args:
    stage = "wait"
elif "rollout" in args:
    stage = "agent" if "deployment/vk-agent" in args else "monitor"
else:
    assert args[0] == "kustomize"
    stage = "render"
with open(os.environ["COMMAND_LOG"], "a") as stream:
    stream.write(json.dumps({"stage": stage, "args": args}) + "\\n")
if stage == os.environ.get("FAIL_STAGE"):
    sys.exit(43)
"""
    )
    binary.chmod(0o700)
    return {
        "PATH": os.pathsep.join([str(tmp_path), str(Path(envsubst).parent), os.defpath]),
        "PROJECT_ID": "dummy-project",
        "FLIGHT_PROVIDER": "aerodatabox",
        "COMMAND_LOG": str(tmp_path / "commands.jsonl"),
        "FAIL_STAGE": failure,
        "TMPDIR": str(tmp_path),
    }


@pytest.mark.parametrize(
    "failure", ["", "bootstrap", "delete", "migration", "wait", "workload", "agent", "monitor"]
)
def test_migration_and_rollout_are_ordered_and_fail_closed(tmp_path, failure):
    env = _environment(tmp_path, failure)
    result = subprocess.run(["sh", str(SCRIPT)], env=env, capture_output=True, timeout=10)
    rows = [json.loads(line) for line in Path(env["COMMAND_LOG"]).read_text().splitlines()]
    stages = ["bootstrap", "delete", "migration", "wait", "workload", "agent", "monitor"]
    expected = stages[: stages.index(failure) + 1] if failure else stages
    assert [row["stage"] for row in rows] == expected
    assert result.returncode == (43 if failure else 0), result.stderr.decode()
    for row in rows:
        if row["stage"] in {"bootstrap", "migration", "workload"}:
            assert row["args"][-2:] == ["-l", f"vayca.io/deploy-stage={row['stage']}"]
        elif row["stage"] == "wait":
            assert row["args"] == [
                "-n",
                "vk-sandbox",
                "wait",
                "--for=condition=complete",
                "job/vk-agent-migrate",
                "--timeout=180s",
            ]
        elif row["stage"] == "delete":
            assert row["args"] == [
                "-n",
                "vk-sandbox",
                "delete",
                "job",
                "vk-agent-migrate",
                "--ignore-not-found",
                "--wait=true",
            ]
        else:
            assert row["args"] == [
                "-n",
                "vk-sandbox",
                "rollout",
                "status",
                f"deployment/vk-{row['stage']}",
                "--timeout=180s",
            ]
    assert not list(tmp_path.glob("vayca-k8s.*"))  # Only the script's render directory is cleaned.


def test_render_mode_never_applies_or_deletes(tmp_path):
    env = _environment(tmp_path)
    result = subprocess.run(
        ["sh", str(SCRIPT), "--render-only"], env=env, capture_output=True, timeout=10
    )
    rows = [json.loads(line) for line in Path(env["COMMAND_LOG"]).read_text().splitlines()]
    assert result.returncode == 0 and [row["stage"] for row in rows] == ["render"]


@pytest.mark.parametrize(
    "change,args",
    [({"NAMESPACE": "another-project"}, []), ({}, ["--wrong"]), ({}, ["--render-only", "extra"])],
)
def test_invalid_deployment_scope_never_calls_kubectl(tmp_path, change, args):
    env = {**_environment(tmp_path), **change}
    result = subprocess.run(["sh", str(SCRIPT), *args], env=env, capture_output=True, timeout=10)
    assert result.returncode != 0
    assert not Path(env["COMMAND_LOG"]).exists()


def test_every_manifest_has_the_correct_stage():
    base = ROOT / "infra/kubernetes/base"
    kinds = {
        "Namespace": "bootstrap",
        "ConfigMap": "bootstrap",
        "ServiceAccount": "bootstrap",
        "SecretProviderClass": "bootstrap",
        "Job": "migration",
        "Deployment": "workload",
        "Service": "workload",
    }
    resources = yaml.safe_load((base / "kustomization.yaml").read_text())["resources"]
    for resource in resources:
        for document in yaml.safe_load_all((base / resource).read_text()):
            assert (
                document["metadata"]["labels"]["vayca.io/deploy-stage"] == kinds[document["kind"]]
            )
