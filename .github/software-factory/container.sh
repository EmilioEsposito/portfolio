#!/bin/bash
# Prepares a cloud container for work on this repository: the pinned tools, the packages and a local
# test database. The software factory's worker uses it, and so can any cloud session. It holds no key.
# It can run again at any time. If it worked, the settings for each shell are in /tmp/portfolio-settings.sh.
set -euo pipefail
cd "$(dirname "$0")/../.."
settings=/tmp/portfolio-settings.sh
rm -f "$settings"
new="$(mktemp)"
CLAUDE_CODE_REMOTE=true CLAUDE_ENV_FILE="$new" bash .claude/setup_remote.sh
cat >> "$new" <<'ENV'
export NODE_USE_ENV_PROXY=1
# A container that was saved and started again has the database, but it does not run.
pg_isready -q -h localhost || service postgresql start > /dev/null
ENV
mv "$new" "$settings"
