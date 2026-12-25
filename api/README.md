# FastAPI backend

The API serves authenticated Sernia operations and public showing bookings. `index.py`
mounts routers and owns the application startup lifecycle; feature modules live
under `src/`. Feature modules own their SQLAlchemy models; shared settings and Alembic migrations
live in `src/database/`.

From the repository root, after [development setup](../docs/DEVELOPMENT.md):

```bash
pnpm fastapi-dev
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

The launcher resolves API configuration without printing credentials. API docs
are available at `http://localhost:8000/api/docs`. Tests live in `src/tests/`;
live provider tests are excluded by default.

Start with the guides for [Sernia Relay](src/sernia_ai/agent_messaging/README.md),
[Sernia AI](src/sernia_ai/README.md), [Zillow Leads Agent](src/zillow_leads/README.md),
[rental listings](src/rental_listings/README.md), [SMS](src/open_phone/README.md),
[Google](src/google/README.md), and [schedulers](src/schedulers/README.md).
Production builds use [Dockerfile](Dockerfile) and
[railway_fastapi.json](railway_fastapi.json).

## HTTP request limits

The API and the MCP listener accept request bodies up to 1 MiB by default.
The 15-second deadline covers upload only. A larger body gets 413 and a late
one gets 408. The shared middleware checks both the declared and received
lengths and passes the original bytes to signature verifiers.

Public booking forms accept 32 KiB and Relay events accept 8 KiB. [Staff
chat](src/utils/README.md) keeps its own size and time limits, and authenticates
the caller before reading attachments.

## Packages

Every package is Sernia operations or shared infrastructure.
[`test_api_package_layout.py`](src/tests/test_api_package_layout.py) fails when a
package is added or removed without being classified. The last column is the
URL prefix of each package's routes; "none" means it serves no routes.

| Package | Serves | Mounted at |
|---------|--------|------------|
| `adhoc/` | Sernia | none; a one-off Sernia AI token analysis script |
| `agent_conversations/` | Sernia | `/api/agent-conversations`, `/api/sernia-ai` (also `/api/sernia-ai/push`) |
| `clickup/` | Sernia | none; scheduled jobs |
| `contact/` | Sernia | `/api/contacts` |
| `google/` | Sernia | `/api/google` |
| `open_phone/` | Sernia | `/api/open_phone` |
| `rental_listings/` | Sernia | `/api/rental-listings` |
| `sernia_mcp_host/` | Sernia operations | [Dedicated MCP hostname](src/sernia_mcp_host/README.md) at `/mcp` when enabled |
| `sernia_ai/` | Sernia | `/api/sernia-ai` |
| `sernia_knowledge/` | Sernia | `/api/sernia-knowledge` |
| `showing_bookings/` | Sernia | `/api/showing-bookings` |
| `team_tasks/` | Sernia | `/api/team-tasks` (the team's Tasks page: open ClickUp and Quo tasks) |
| `zillow_leads/` | Sernia | `/api/zillow-leads` (settings, and the lead inbox's `/threads`), `/api/sernia-ai/zillow-leads` (the settings' old address) |
| `apscheduler_service/` | Shared | `/api/apscheduler` |
| `cron.py` | Shared | `/api/cron` |
| `database/` | Shared | none |
| `push/` | Shared | `/api/push` (Expo app tokens) |
| `schedulers/` | Shared | `/api/schedulers` |
| `user/` | Shared | `/api/user` |
| `utils/` | Shared | none |
