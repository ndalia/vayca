#!/bin/sh
set -eu

repo=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
node_tools="$repo/.ci-tools/node_modules/.bin"

if [ -x "$node_tools/node" ] && [ -x "$node_tools/pnpm" ]; then
  PATH="$node_tools:$PATH"
  export PATH
else
  node_major=$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || true)
  pnpm_version=$(pnpm --version 2>/dev/null || true)
  if [ "$node_major" != "24" ] || [ "$pnpm_version" != "12.0.0" ]; then
    command -v npm >/dev/null 2>&1 || {
      echo 'npm is required to install the repository-local Node 24/pnpm 12 toolchain.' >&2
      exit 1
    }
    npm install --prefix "$repo/.ci-tools" node@24 pnpm@12.0.0
    PATH="$node_tools:$PATH"
    export PATH
  fi
fi

if [ "$(node -p 'process.versions.node.split(".")[0]')" != "24" ]; then
  echo 'VAYCA worktrees require Node 24.' >&2
  exit 1
fi
if [ "$(pnpm --version)" != "12.0.0" ]; then
  echo 'VAYCA worktrees require pnpm 12.0.0.' >&2
  exit 1
fi
command -v uv >/dev/null 2>&1 || {
  echo 'uv is required for the Python agent service.' >&2
  exit 1
}

# Keep uv's cache inside this worktree so managed Codex environments do not
# depend on a writable user-level cache.
uv_cache="$repo/.uv-cache"
mkdir -p "$uv_cache"
UV_CACHE_DIR="$uv_cache"
export UV_CACHE_DIR

# Generate only ignored, development defaults. Never copy the source checkout's env files:
# the existing ones can contain provider keys, admin credentials, or database credentials.
if [ ! -f "$repo/.env" ] && [ -f "$repo/.env.example" ]; then
  cp "$repo/.env.example" "$repo/.env"
fi
if [ ! -f "$repo/services/vayca-agent/.env" ] && [ -f "$repo/services/vayca-agent/.env.example" ]; then
  cp "$repo/services/vayca-agent/.env.example" "$repo/services/vayca-agent/.env"
fi

cd "$repo"
pnpm install --frozen-lockfile

cd "$repo/services/vayca-agent"
uv sync --frozen --dev --python 3.12

cd "$repo"
pnpm build
