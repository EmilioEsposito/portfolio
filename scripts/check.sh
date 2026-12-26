#!/usr/bin/env bash
# Checks to pass before calling a change done, for people and any coding agent.
#
#   scripts/check.sh          fast checks for the areas that differ from origin/main
#   scripts/check.sh --full   every area, plus the backend suite and the web build
#
# A check that passes prints one line, because an agent reads the whole output. After a
# failure the others still run, and the failures are listed at the end. CI
# (.github/workflows/tests.yml) stays the full contract: it adds the browser test and the
# production images.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

FULL=false
case "${1:-}" in
  "") ;;
  --full) FULL=true ;;
  *) echo "usage: scripts/check.sh [--full]" >&2; exit 64 ;;
esac

# Committed, uncommitted and untracked files that differ from main. Without origin/main
# (a shallow clone, say) every tracked file counts, so nothing is skipped by accident.
if BASE=$(git merge-base origin/main HEAD 2>/dev/null); then
  CHANGED=$(git diff --name-only "$BASE"; git ls-files --others --exclude-standard)
else
  CHANGED=$(git ls-files)
fi

changed() { $FULL || grep -qE "$1" <<<"$CHANGED"; }

FAILED=()
RAN=0
LOGS=$(mktemp -d) || exit 1
check() {
  local name="$1"
  shift
  RAN=$((RAN + 1))
  local log="$LOGS/$RAN.log"
  printf '%s: ' "$name"
  if "$@" >"$log" 2>&1; then
    echo "ok"
    return
  fi
  FAILED+=("$name")
  echo "FAILED. The last lines of $log:"
  tail -n 60 "$log" # The tools sum up at the end.
  echo
}

mcp_tests() { (cd apps/sernia_mcp && uv run pytest -q -m 'not live'); }

if changed '(^|/)(Dockerfile|pyproject\.toml|package\.json|\.python-version|\.nvmrc)$|^\.github/workflows/|^scripts/((check_runtime_versions|onepassword_dev)\.py|node-linux\.sha256)$'; then
  check "runtime versions" uv run python scripts/check_runtime_versions.py
fi
if changed '\.py$|(^|/)(pyproject\.toml|ruff\.toml|uv\.lock)$'; then
  check "ruff check" uv run ruff check .
  check "ruff format" uv run ruff format --check .
  check "unused Python code" scripts/check_unused_python.sh
fi
if changed '^(apps/web-react-router|packages|patches)/|^(package\.json|pnpm-.*\.yaml)$'; then
  check "unused web code" ./scripts/worktree-run.sh pnpm --filter web-react-router unused
  check "web typecheck" ./scripts/worktree-run.sh pnpm --filter web-react-router typecheck
  check "web tests" ./scripts/worktree-run.sh pnpm --filter web-react-router test
fi
if changed '^(\.claude|\.codex|\.agents|apps/my-expo-app|packages|patches|scripts/tests)/|^scripts/((check|worktree-run|setup-remote-node)\.sh|node-linux\.sha256)$|^(\.nvmrc|package\.json|pnpm-.*\.yaml)$'; then
  check "security and agent setup tests" ./scripts/worktree-run.sh pnpm test:security
fi
if changed '^apps/sernia_mcp/'; then
  check "connector tests" mcp_tests
fi
if changed '^logfire/dashboards/'; then
  check "dashboard snapshots" python3 logfire/dashboards/render.py --check
fi

if $FULL; then
  if [[ "$(git rev-parse --git-dir)" == "$(git rev-parse --git-common-dir)" ]]; then
    # Not a linked worktree: pytest uses the configured database, as in CI.
    check "backend tests" uv run pytest -q
  else
    check "backend tests" ./scripts/worktree-test.sh -q
  fi
  check "web build" ./scripts/worktree-run.sh pnpm build
elif changed '^api/|^conftest\.py$|^pytest\.ini$'; then
  echo "Backend code changed: also run the tests that cover it, or scripts/check.sh --full."
fi

echo
if ((${#FAILED[@]})); then
  echo "Failed: $(IFS=,; echo "${FAILED[*]}" | sed 's/,/, /g')"
  exit 1
fi
rm -r "$LOGS"
echo "Passed: $RAN check(s)."
