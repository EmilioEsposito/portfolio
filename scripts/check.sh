#!/usr/bin/env bash
# Checks to pass before calling a change done. The same command serves people, any coding
# agent, and the cloud Stop hook.
#
#   scripts/check.sh          fast checks for the areas that differ from origin/main
#   scripts/check.sh --full   every area, plus the backend suite and the web build
#
# Every check runs even after a failure, and the failures are listed at the end. CI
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

CLOUD=false
if [[ "${CLAUDE_CODE_REMOTE:-}" == true || "${CODEX_CLOUD:-}" == 1 || -n "${CODEX_ENVIRONMENT_ID:-}" ]]; then
  CLOUD=true
fi

# Committed, uncommitted and untracked files that differ from main. Without origin/main
# (a shallow clone, say) every tracked file counts, so nothing is skipped by accident.
if BASE=$(git merge-base origin/main HEAD 2>/dev/null); then
  CHANGED=$(git diff --name-only "$BASE"; git ls-files --others --exclude-standard)
else
  CHANGED=$(git ls-files)
fi

changed() { $FULL || grep -qE "$1" <<<"$CHANGED"; }

# Local shells can carry an old Node; the wrapper selects the pinned one. Cloud images
# install their own toolchain.
tool() { if $CLOUD; then "$@"; else ./scripts/worktree-run.sh "$@"; fi; }

FAILED=()
RAN=0
check() {
  local name="$1"
  shift
  RAN=$((RAN + 1))
  echo "==> $name"
  "$@" || FAILED+=("$name")
}

mcp_tests() { (cd apps/sernia_mcp && uv run pytest -q -m 'not live'); }

if changed '(^|/)(Dockerfile|pyproject\.toml|package\.json|\.python-version|\.nvmrc)$|^\.github/workflows/|^scripts/(check_runtime_versions|onepassword_dev)\.py$'; then
  check "runtime versions" uv run python scripts/check_runtime_versions.py
fi
if changed '\.py$|(^|/)(pyproject\.toml|ruff\.toml|uv\.lock)$'; then
  check "ruff check" uv run ruff check .
  check "ruff format" uv run ruff format --check .
fi
if changed '^(apps/web-react-router|packages|patches)/|^(package\.json|pnpm-.*\.yaml)$'; then
  check "web typecheck" tool pnpm --filter web-react-router typecheck
  check "web tests" tool pnpm --filter web-react-router test
fi
if changed '^(\.claude|\.codex|\.agents|apps/my-expo-app|packages|patches|scripts/tests)/|^scripts/check\.sh$|^(package\.json|pnpm-.*\.yaml)$'; then
  check "security and agent setup tests" tool pnpm test:security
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
  check "web build" tool pnpm build
elif changed '^api/|^conftest\.py$|^pytest\.ini$'; then
  echo "Backend code changed: also run the tests that cover it, or scripts/check.sh --full."
fi

echo
if ((${#FAILED[@]})); then
  echo "Failed: $(IFS=,; echo "${FAILED[*]}" | sed 's/,/, /g')"
  exit 1
fi
echo "Passed: $RAN check(s)."
