#!/bin/sh
# Shared by GitHub Actions and the local pre-push hook. Never auto-fix source files.
set -eu
repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo"
if [ -z "${UV_CACHE_DIR:-}" ]; then
  UV_CACHE_DIR="$repo/.uv-cache"
  export UV_CACHE_DIR
fi
if [ -d "$repo/.ci-tools/node_modules/.bin" ]; then
  PATH="$repo/.ci-tools/node_modules/.bin:$PATH"
  export PATH
fi
mode=${1:-all}
case "$mode" in workspace|agent|all) ;; *) echo 'Usage: sh tools/check-ci.sh [workspace|agent|all]' >&2; exit 2 ;; esac

agent_checks() (
  cd "$repo/services/vayca-agent"
  # These tests drop tables. Accept only an explicitly configured, local test database.
  python3 - <<'PY'
import os
from urllib.parse import urlsplit

url = urlsplit(os.environ.get("TEST_DATABASE_URL", ""))
if (url.scheme != "postgresql+psycopg" or url.hostname not in {"localhost", "127.0.0.1", "::1"}
        or url.path != "/vayca_test" or url.query or url.fragment):
    raise SystemExit("Set TEST_DATABASE_URL to a dedicated local PostgreSQL database named vayca_test. Integration tests must not be skipped or use real trip data.")
PY
  export APP_ENV=test
  export UV_PYTHON=3.12
  export UV_PROJECT_ENVIRONMENT="$repo/services/vayca-agent/.venv-ci"
  uv sync --frozen --python 3.12
  uv run --frozen ruff check src tests scripts evals
  uv run --frozen ruff format --check src tests scripts evals
  uv run --frozen pytest -q tests/integration/test_traveler_harness.py --tb=short
  uv run --frozen pytest -q --tb=short
  node --test tests/editor_navigation.test.cjs
)

workspace_checks() (
  if [ "$(node -p 'process.versions.node.split(".")[0]')" != 24 ]; then
    echo 'Node 24 is required to match CI. Run nvm use (or install Node 24).' >&2
    exit 1
  fi
  if [ "$(pnpm --version)" != 12.0.0 ]; then
    echo 'pnpm 12.0.0 is required to match CI.' >&2
    exit 1
  fi
  pnpm install --frozen-lockfile
  pnpm format:check
  pnpm lint
  pnpm typecheck
  pnpm test
  pnpm build
  git diff --exit-code -- packages/contracts/openapi.snapshot.json
)

case "$mode" in
  agent) agent_checks ;;
  workspace) workspace_checks ;;
  all) agent_checks; workspace_checks ;;
esac
