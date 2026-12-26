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
  echo "Remove what nothing uses. If it has to stay, add it to ignore_names in [tool.vulture] and say why."
  exit 1
fi
