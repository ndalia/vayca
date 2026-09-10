"""The local gate must fail closed and stay shared with GitHub Actions."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]


@pytest.mark.parametrize(
    "database",
    [
        "",
        "postgresql+psycopg://localhost/production",
        "postgresql+psycopg://remote.example/vayca_test",
    ],
)
def test_agent_gate_rejects_missing_or_unsafe_database(database):
    result = subprocess.run(
        ["sh", str(ROOT / "tools/check-ci.sh"), "agent"],
        env={**os.environ, "TEST_DATABASE_URL": database},
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "dedicated local PostgreSQL" in result.stderr


def test_agent_gate_checks_all_roots_and_propagates_failure(tmp_path):
    log = tmp_path / "commands"
    uv = tmp_path / "uv"
    uv.write_text(
        '#!/bin/sh\n[ "$UV_PYTHON" = 3.12 ] || exit 19\necho "$*" >> "$CHECK_LOG"\n'
        'case "$*" in *"ruff format"*) exit 17 ;; esac\n'
    )
    uv.chmod(0o755)
    result = subprocess.run(
        ["sh", str(ROOT / "tools/check-ci.sh"), "agent"],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CHECK_LOG": str(log),
            "TEST_DATABASE_URL": "postgresql+psycopg://localhost/vayca_test",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 17
    assert log.read_text().splitlines() == [
        "sync --frozen --python 3.12",
        "run --frozen ruff check src tests scripts evals",
        "run --frozen ruff format --check src tests scripts evals",
    ]
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "sh tools/check-ci.sh workspace" in workflow
    assert "sh ../../tools/check-ci.sh agent" in workflow


def test_pre_push_checks_exact_clean_head_and_blocks_gate_failure(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    gate = tmp_path / "tools/check-ci.sh"
    gate.parent.mkdir()
    gate.write_text("#!/bin/sh\nexit 23\n")
    git("add", ".")
    git(
        "-c", "user.name=CI Test", "-c", "user.email=ci@example.invalid", "commit", "-qm", "fixture"
    )
    head = git("rev-parse", "HEAD")

    def push(sha):
        return subprocess.run(
            ["sh", str(ROOT / ".githooks/pre-push")],
            cwd=tmp_path,
            input=f"refs/heads/main {sha} refs/heads/main {'0' * 40}\n",
            text=True,
            capture_output=True,
        )

    assert push(head).returncode == 23
    assert "check out the branch" in push("1" * 40).stderr
    gate.write_text("#!/bin/sh\nexit 0\n")
    assert "commit or stash" in push(head).stderr
    git("add", ".")
    git(
        "-c",
        "user.name=CI Test",
        "-c",
        "user.email=ci@example.invalid",
        "commit",
        "-qm",
        "passing gate",
    )
    head = git("rev-parse", "HEAD")
    assert push(head).returncode == 0
    gate.write_text("#!/bin/sh\necho changed > generated.txt\n")
    git("add", ".")
    git(
        "-c",
        "user.name=CI Test",
        "-c",
        "user.email=ci@example.invalid",
        "commit",
        "-qm",
        "mutating gate",
    )
    head = git("rev-parse", "HEAD")
    assert "source changed during checks" in push(head).stderr
