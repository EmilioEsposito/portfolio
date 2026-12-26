#!/usr/bin/env bash
# Lists Python functions and classes that nothing uses. What it leaves out, and why, is in
# [tool.vulture] in pyproject.toml.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1

found=$(uv run vulture)
status=$?
# 0 means that it found nothing and 3 that it found something. Anything else is an error.
if ((status != 0 && status != 3)); then
  exit "$status"
fi
# It also lists fields and methods, but libraries such as pydantic often use those by name.
if unused=$(grep -E ': unused (function|class) ' <<<"$found"); then
  echo "$unused"
  echo "Nothing uses these yet. If the change is not finished, leave them for now. When it is, remove"
  echo "them, or add them to ignore_names in [tool.vulture] in pyproject.toml and say why."
  exit 1
fi
