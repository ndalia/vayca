#!/bin/sh
set -eu

repo=$(git rev-parse --show-toplevel)
default_root=$(CDPATH= cd -- "$repo/.." && pwd)/vayca-worktrees
worktree_root=${VAYCA_WORKTREE_ROOT:-$default_root}

lane_names='replan-planner itinerary-ui evals-reliability integrations'

branch_for() {
  case "$1" in
    replan-planner) printf '%s\n' 'codex/replan-planner' ;;
    itinerary-ui) printf '%s\n' 'codex/itinerary-ui' ;;
    evals-reliability) printf '%s\n' 'codex/evals-reliability' ;;
    integrations) printf '%s\n' 'codex/integrations' ;;
    *) echo "Unknown workstream: $1" >&2; exit 2 ;;
  esac
}

path_for() {
  case "$1" in
    replan-planner) printf '%s\n' "$worktree_root/vayca-replan" ;;
    itinerary-ui) printf '%s\n' "$worktree_root/vayca-itinerary" ;;
    evals-reliability) printf '%s\n' "$worktree_root/vayca-evals" ;;
    integrations) printf '%s\n' "$worktree_root/vayca-integrations" ;;
    *) echo "Unknown workstream: $1" >&2; exit 2 ;;
  esac
}

base_ref() {
  if git show-ref --verify --quiet refs/heads/master; then
    printf '%s\n' master
  elif git show-ref --verify --quiet refs/heads/main; then
    printf '%s\n' main
  else
    git branch --show-current
  fi
}

status_for() {
  path=$1
  if [ ! -d "$path" ]; then
    printf '%s\n' missing
    return
  fi
  if [ -n "$(git -C "$path" status --porcelain)" ]; then
    printf '%s\n' dirty
  else
    printf '%s\n' clean
  fi
}

list_worktrees() {
  printf '%-20s %-44s %-28s %s\n' NAME PATH BRANCH STATUS
  for lane in $lane_names; do
    path=$(path_for "$lane")
    branch=$(branch_for "$lane")
    if [ -d "$path" ]; then
      checked_out=$(git -C "$path" branch --show-current)
      [ -n "$checked_out" ] || checked_out='detached'
      printf '%-20s %-44s %-28s %s\n' "$lane" "$path" "$checked_out" "$(status_for "$path")"
    else
      printf '%-20s %-44s %-28s %s\n' "$lane" "$path" "$branch" missing
    fi
  done
  printf '\nGit worktrees:\n'
  git worktree list
}

ensure_lane() {
  lane=$1
  path=$(path_for "$lane")
  branch=$(branch_for "$lane")
  base=$(base_ref)

  if [ -e "$path" ]; then
    if [ ! -d "$path/.git" ] && [ ! -f "$path/.git" ]; then
      echo "Refusing to use non-worktree path: $path" >&2
      exit 1
    fi
    checked_out=$(git -C "$path" branch --show-current)
    if [ "$checked_out" != "$branch" ]; then
      echo "$lane exists at $path on ${checked_out:-detached}; leaving it unchanged." >&2
    else
      echo "$lane already exists: $path ($branch)"
    fi
    return
  fi

  mkdir -p "$worktree_root"
  if git show-ref --verify --quiet "refs/heads/$branch"; then
    git worktree add "$path" "$branch"
  else
    git worktree add -b "$branch" "$path" "$base"
  fi
  echo "created $lane at $path ($branch)"
}

setup_lane() {
  lane=$1
  path=$(path_for "$lane")
  [ -d "$path" ] || { echo "Cannot set up missing worktree: $path" >&2; exit 1; }
  "$path/scripts/codex/setup-worktree.sh"
}

usage() {
  cat >&2 <<'EOF'
Usage: scripts/codex/worktrees.sh list
       scripts/codex/worktrees.sh create [--setup] [workstream ...]

Workstreams: replan-planner itinerary-ui evals-reliability integrations
Set VAYCA_WORKTREE_ROOT to override the default ../vayca-worktrees location.
EOF
  exit 2
}

command=${1:-list}
case "$command" in
  list|status)
    [ "$#" -eq 1 ] || usage
    list_worktrees
    ;;
  create)
    shift
    setup=false
    if [ "${1:-}" = "--setup" ]; then
      setup=true
      shift
    fi
    if [ "$#" -eq 0 ]; then
      lanes=$lane_names
    else
      lanes="$*"
    fi
    for lane in $lanes; do
      ensure_lane "$lane"
      if [ "$setup" = true ]; then
        setup_lane "$lane"
      fi
    done
    ;;
  *) usage ;;
esac
