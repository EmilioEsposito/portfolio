#!/bin/bash
#
# ensure-postgres.sh - Ensure PostgreSQL is running via docker-compose
#
# Usage: ./scripts/ensure-postgres.sh
#
# Idempotent: safe to run multiple times. Starts postgres if not running,
# does nothing if already running. Waits for postgres to be ready.
#

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log_info() { echo -e "${BLUE}[INFO]${NC} $1"; }
log_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

main() {
    # All linked worktrees share the primary checkout's local Postgres.
    local common
    common=$(git rev-parse --path-format=absolute --git-common-dir)
    cd "$(dirname "$common")"
    if pg_isready -h 127.0.0.1 -p 5432 -U portfolio -q; then
        return
    fi

    log_info "Ensuring PostgreSQL is running..."

    # Verify docker compose is available
    if ! docker compose version &>/dev/null; then
        log_error "docker compose not found. Please install Docker Desktop or Docker Compose V2."
        exit 1
    fi

    # Start postgres via docker compose (idempotent - does nothing if already running)
    docker compose --env-file /dev/null up -d postgres

    # Wait for postgres to be ready (up to 30 seconds)
    local max_attempts=30
    local attempt=1
    while ! pg_isready -h 127.0.0.1 -p 5432 -U portfolio -q 2>/dev/null; do
        if [[ $attempt -ge $max_attempts ]]; then
            log_error "PostgreSQL failed to start after ${max_attempts} seconds"
            exit 1
        fi
        if [[ $attempt -eq 1 ]]; then
            log_info "Waiting for PostgreSQL to be ready..."
        fi
        sleep 1
        ((attempt++))
    done

    log_success "PostgreSQL is running"
}

main
