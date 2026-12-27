#!/usr/bin/env bash
set -euo pipefail
# Run from the repository root in disposable Linux development environments, which often come with an
# older pip and uv than this repository accepts (docs/PYTHON_TRUST.md). Installs the pinned ones into
# a folder of their own, because Debian's Python refuses to replace its pip.
trust=apps/sernia_mcp/trust
tools="$HOME/.local/share/portfolio/tools"
bin="$HOME/.local/share/portfolio/bin" # only uv, so that python3 stays the system's
uv="$(grep -oPm1 'astral-sh/uv:\K[\d.]+' api/Dockerfile)"

# Without root, or with a read-only store, the check below still refuses a bad certificate.
if [[ -w /etc/ca-certificates.conf ]]; then
  sh "$trust/distrust-emsign.sh" >/dev/null
fi
if [[ "$("$bin/uv" --version 2>/dev/null)" != "uv $uv"* ]]; then
  python3 -m venv --clear "$tools"
  sh "$trust/bootstrap-pip.sh" "$tools/bin/python" >/dev/null
  "$tools/bin/python" -m pip install --quiet certifi "uv==$uv"
  mkdir -p "$bin"
  ln -sf "$tools/bin/uv" "$tools/bin/uvx" "$bin"
fi
PATH="$bin:$PATH" "$tools/bin/python" "$trust/check_python_trust.py" --require-uv
