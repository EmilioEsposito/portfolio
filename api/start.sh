#!/bin/sh
set -e

# Validate the target before any database connection or migration.
if [ -n "${PORTFOLIO_PREVIEW_MODE:-}" ]; then
    python3 -m api.src.database.preview_seed --check
fi

# Wait for database to be ready before running migrations
echo ">>> Waiting for database to be ready..."
python3 -c "from api.src.database.database import wait_for_db; wait_for_db()"

# Run database migrations
echo ">>> Running database migrations..."
alembic upgrade head
echo ">>> Migrations completed successfully"

if [ -n "${PORTFOLIO_PREVIEW_MODE:-}" ]; then
    python3 -m api.src.database.preview_seed
fi

# Start the Hypercorn server
# Command to run the Hypercorn server
# api.index:app is importable via the editable install (uv sync)
# Uses the PORT environment variable if set by the platform (e.g., Railway), otherwise defaults to 8000.
# Binds to IPv6 ([::]) as required for Railway Private Networking.
echo ">>> Starting FastAPI with Hypercorn server..."
# Only a Railway replica running this service may select its hosted inference key.
export PORTFOLIO_HOSTED_API="${RAILWAY_REPLICA_ID:+1}"
exec hypercorn api.index:app --bind [::]:${PORT:-8000} --keep-alive 120

