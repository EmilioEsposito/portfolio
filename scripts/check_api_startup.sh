#!/usr/bin/env bash
# Exercise the real entrypoint and migrations. The API can only reach this database.
set -euo pipefail
image=${1:?Pass the built API image}
network=$(docker network create --internal "portfolio-startup-$$-$RANDOM")
db=""
api=""
cleanup() {
  for id in "$api" "$db"; do
    if [[ -n "$id" ]]; then
      docker stop --time 2 "$id" >/dev/null || true
      docker rm --volumes "$id" >/dev/null || true
    fi
  done
  docker network rm "$network" >/dev/null
}
trap cleanup EXIT
db=$(docker run -d --network "$network" --network-alias db \
  --tmpfs /var/lib/postgresql/data -e POSTGRES_USER=portfolio -e POSTGRES_PASSWORD=portfolio postgres:16)
url=postgresql://portfolio:portfolio@db:5432/portfolio
api=$(docker run -d --network "$network" \
  -e DATABASE_URL="$url" -e DATABASE_URL_UNPOOLED="$url" -e DATABASE_REQUIRE_SSL=false \
  -e OPENAI_API_KEY=test-only -e PORTFOLIO_OPENROUTER_API_KEY=test-only -e ANTHROPIC_API_KEY=test-only \
  -e CLICKUP_API_KEY=test-only -e CLERK_SECRET_KEY=test-only -e CLERK_WEBHOOK_SECRET=test-only \
  -e TWILIO_ACCOUNT_SID=test-only -e TWILIO_AUTH_TOKEN=test-only -e QUO_WEBHOOK_SECRET=test-only \
  -e SESSION_SECRET_KEY=test-only -e GOOGLE_OAUTH_CLIENT_ID=test-only -e GOOGLE_OAUTH_CLIENT_SECRET=test-only \
  -e GOOGLE_OAUTH_REDIRECT_URI=http://localhost:8000/api/oauth/callback \
  -e SERNIA_TEAM_PHONE=+14125550100 -e TWILIO_ESCALATION_FROM_NUMBER=+14125550199 \
  -e SERNIA_MCP_HOSTNAME=mcp.example.test -e SERNIA_MCP_BASE_URL=https://mcp.example.test \
  -e SERNIA_MCP_CLERK_OAUTH_CLIENT_ID=fixture-client -e FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID=fixture-client \
  -e FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET=test-only -e FASTMCP_SERVER_AUTH_CLERK_DOMAIN=test.clerk.accounts.dev \
  -e BACKGROUND_AUTOMATION_ENABLED=false -e PYTHON_DOTENV_DISABLED=1 -e LOGFIRE_SEND_TO_LOGFIRE=false "$image")

if ! docker exec -i "$api" python - <<'PY'
import http.client
import time

deadline = time.monotonic() + 150
for host, route in [("api.example.test", "/api/health"), ("mcp.example.test", "/health")]:
    while True:
        conn = http.client.HTTPConnection("127.0.0.1", 8000, timeout=3)
        try:
            conn.request("GET", route, headers={"Host": host})
            status = conn.getresponse().status
            print(host, route, status)
            if status != 200:
                raise SystemExit(1)
            break
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
        finally:
            conn.close()
PY
then
  docker logs --tail 40 "$api" >&2 || true
  exit 1
fi
