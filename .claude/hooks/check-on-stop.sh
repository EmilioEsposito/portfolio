#!/bin/bash
# Stop hook: in Claude Code cloud sessions, run scripts/check.sh before the turn ends and
# send failures back to the agent. Local sessions skip it, because someone is there to
# steer and every pause for a question would wait for the checks.
#
# Exit 2 keeps the turn going with stderr as the reason. Any other failure code would let
# it end. After three failed tries it stops blocking and says so; CI still runs on the PR.

[ "$CLAUDE_CODE_REMOTE" = "true" ] || exit 0

INPUT=$(cat)
cd "$CLAUDE_PROJECT_DIR" || exit 0
[ -x scripts/check.sh ] || exit 0

STATE=$(git rev-parse --absolute-git-dir) || exit 0
TRIES_FILE="$STATE/portfolio-check-tries"
LOG="$STATE/portfolio-check.log"

# A stop that no hook caused starts a new count.
echo "$INPUT" | grep -qE '"stop_hook_active": *true' || rm -f "$TRIES_FILE"

if ./scripts/check.sh >"$LOG" 2>&1 </dev/null; then
  rm -f "$TRIES_FILE"
  exit 0
fi

TRIES=$(($(cat "$TRIES_FILE" 2>/dev/null || echo 0) + 1))
if [ "$TRIES" -gt 3 ]; then
  rm -f "$TRIES_FILE"
  echo '{"systemMessage":"scripts/check.sh still fails after three tries. The work is not verified."}'
  exit 0
fi
echo "$TRIES" >"$TRIES_FILE"

{
  tail -n 60 "$LOG"
  echo "scripts/check.sh failed. Fix the cause. If something outside this change blocks it, say what and stop instead of weakening a check."
} >&2
echo "Checks failed"
exit 2
