#!/bin/bash
# PostToolUse hook: format the Python files an agent just edited, so CI's ruff checks
# never fail for a formatting-only reason. Registered by Claude Code and by Codex.
#
# Claude Code sends the edited path in tool_input.file_path. Codex sends the apply_patch
# text in tool_input.command, which can name several files relative to the session's cwd.
#
# Fail-soft: any problem (no ruff, no jq, a parse error) exits 0, so it never blocks an
# edit. Ruff finds the nearest config, so apps/sernia_mcp/ files use that project's.

INPUT=$(cat)
CWD=$(echo "$INPUT" | jq -r '.cwd // empty' 2>/dev/null)

echo "$INPUT" | jq -r '
  (.tool_input.file_path // empty),
  ((.tool_input.command // empty) | strings | split("\n")[]
    | capture("^\\*\\*\\* (Add File|Update File|Move to): (?<path>.+?)\\s*$") | .path)
' 2>/dev/null | while IFS= read -r FILE; do
  case "$FILE" in
    *.py) ;;
    *) continue ;;
  esac
  [[ "$FILE" == /* ]] || FILE="${CWD:-$PWD}/$FILE"
  [ -f "$FILE" ] || continue

  # Prefer the ruff locked by the checkout that holds the file, then any on PATH.
  ROOT=$(git -C "$(dirname "$FILE")" rev-parse --show-toplevel 2>/dev/null)
  RUFF="$ROOT/.venv/bin/ruff"
  [ -x "$RUFF" ] || RUFF=$(command -v ruff) || continue

  "$RUFF" check --fix --quiet "$FILE" >/dev/null 2>&1 </dev/null
  "$RUFF" format --quiet "$FILE" >/dev/null 2>&1 </dev/null
done

exit 0
