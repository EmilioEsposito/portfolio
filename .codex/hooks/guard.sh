#!/bin/bash
# Codex PreToolUse adapter: guard.sh <neon|railway>
#
# Runs the shared guard in .claude/hooks/ and translates its answer. Codex has no "ask"
# for PreToolUse hooks: it reports an error and lets the call through. A call that Claude
# Code would prompt for is therefore blocked here, with the reason sent back to the agent.
# An "allow" becomes no output, which leaves the call to Codex's own approval settings.

GUARD="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.claude/hooks" 2>/dev/null && pwd)/$1-guard.sh"

block() {
  echo "$1 Codex hooks cannot prompt, so this call is blocked. Tell the user what you wanted to change and let them make it or choose another route." >&2
  exit 2
}

[ -f "$GUARD" ] || block "The $1 guard script is missing."
OUTPUT=$(bash "$GUARD") || block "The $1 guard failed."

case "$OUTPUT" in
  "" | *'"permissionDecision":"allow"'*) exit 0 ;;
esac

REASON="${OUTPUT#*\"permissionDecisionReason\":\"}"
block "${REASON%%\"*}."
