# Development guide

Run commands from the repository root unless noted. Before installing dependencies
in an older environment, follow [trust setup](PYTHON_TRUST.md). Use Node from [`.nvmrc`](../.nvmrc), the pnpm version pinned in `package.json`, Python **3.14**, [uv](https://docs.astral.sh/uv/), and a development PostgreSQL database. Docker Compose can provide PostgreSQL locally.

### Install and configure

```bash
git clone https://github.com/EmilioEsposito/portfolio.git
cd portfolio
nvm install
# With a user-managed Node install, install the verified pnpm pin if needed.
node scripts/install-pnpm.cjs
pnpm install --frozen-lockfile
uv sync --locked
```

For an existing checkout, deactivate the old virtual environment and run
`uv sync --locked` again. uv rebuilds an incompatible `.venv` with Python 3.14.
Run `uv sync --project apps/sernia_mcp --locked` for the standalone MCP environment.
Confirm the local interpreter with `uv run --locked python --version`.

For macOS, set up [1Password startup](../scripts/README.md#local-1password-startup)
once in your primary checkout. New worktrees inherit that preference. Other
clones accept explicitly injected process variables. The [launcher](../scripts/dev_config.py)
defines each service’s required names. Existing dotenv files are ignored.

Run `pnpm config:check` to see missing names without printing values. For web-only
work, use `pnpm config:check web` and `pnpm dev`. The default backend tests use
dummy credentials. See [how the launcher selects settings](../scripts/README.md#how-settings-reach-each-service)
for local overrides, cloud sessions and troubleshooting.

Keep inference keys server-side. Local operations and evals need a development
value for `PORTFOLIO_OPENROUTER_API_KEY`. See the [inference guide](../api/src/utils/README.md)
and [Google integration guide](../api/src/google/README.md).

### Prepare the database and run

The 1Password launcher selects the Compose database or the worktree’s isolated copy automatically. For manual local setup, configure both API database URLs as `postgresql://portfolio:portfolio@localhost:5432/portfolio` and set `DATABASE_REQUIRE_SSL=false`. For a separate Neon development database, use its pooled/unpooled URLs and `DATABASE_REQUIRE_SSL=true`.

```bash
./scripts/ensure-postgres.sh
# After API configuration checks pass:
.venv/bin/python scripts/dev_config.py api migrate
pnpm dev-with-fastapi
```

`config:check` validates settings without connecting to Postgres. If an older
local Docker volume is missing the `portfolio` database, verify the target
with `docker exec portfolio-postgres psql -U portfolio -d postgres -l`.
Only if absent, create it with `docker exec portfolio-postgres createdb -U portfolio portfolio`
and repeat the migration above. Leave existing databases and volumes in place.

| Service | Default local URL |
| --- | --- |
| Web app | [localhost:5173](http://localhost:5173) |
| API documentation | [localhost:8000/api/docs](http://localhost:8000/api/docs) |
| API through the web proxy | [localhost:5173/api/docs](http://localhost:5173/api/docs) |

For baseline development data, run `pnpm api:python -m api.seed_db` with your selected development database or let the worktree provisioner seed it automatically. See [seed data](#sanitized-seed-data-dev-environments) below.

`pnpm dev` starts only the web app; `pnpm fastapi-dev` starts only the API. Stop the combined launcher with `Ctrl+C`.

The development launcher keeps background automation **off by default**. `BACKGROUND_AUTOMATION_ENABLED=true` enables startup scheduling explicitly. This setting does not disable manually invoked integration endpoints, which can still call external services. Use development accounts and data. See [scheduler documentation](../api/src/schedulers/README.md).

### Tests and isolated worktrees

For an existing local checkout, use the [worktree lifecycle](../docs/WORKTREES.md) when you need an isolated database and collision-safe ports:

```bash
./scripts/worktree-create.sh feature-name
# In the created checkout:
./scripts/worktree-test.sh
```

The provisioner installs dependencies, migrates/seeds the worktree database, and prints its preview URL. The test wrapper uses a separate test database. Cloud sessions already have an isolated checkout; follow [development configuration](../scripts/README.md) there.

For a manually configured, disposable test database, the backend CI sequence is:

```bash
uv run alembic upgrade head
uv run python api/seed_db.py
uv run pytest -q
```

These commands use the selected database, so keep it separate from operational data. The default suite excludes `live` tests; external SMS tests must mock sending. See [`pytest.ini`](../pytest.ini), [`conftest.py`](../conftest.py), and the [CI workflow](../.github/workflows/tests.yml) for the test environment.

This repository is public, so tests and examples use fictional phone numbers (`+1 412 555 01xx`). Live tests that need a real Quo thread or an internal phone read it from the environment and skip when it is unset: `TEST_QUO_CALL_THREAD_PHONE`, `TEST_QUO_GROUP_THREAD_PHONES` (two numbers, comma-separated), `TEST_INTERNAL_SMS_PHONE` and `TEST_INTERNAL_SMS_PHONE_2`. Supply them only to a deliberately selected `pnpm api:python -m pytest -m live ...` command. Keep real recipients out of Git.

[`scripts/check.sh`](../scripts/check.sh) runs the lint, type and unit checks for the areas that differ from `origin/main`, and looks for code there that nothing uses. Add `--full` for every area, the backend suite and the web build. The frontend checks on their own:

```bash
pnpm --filter web-react-router typecheck
pnpm --filter web-react-router test
pnpm --filter web-react-router unused
pnpm build
```

### Docker and mobile

[Compose](../docker-compose.yml) publishes Postgres on `127.0.0.1:5432` only.
For an older container, wait for local worktree jobs to finish, then run
`docker compose --env-file /dev/null up -d postgres` in the updated primary
checkout. This briefly interrupts local connections and preserves the named
volume. Check the binding with `docker port portfolio-postgres 5432/tcp`.

Use the launchers above for local applications so each process receives its
own settings. For image checks use the separate [Docker build commands](PYTHON_TRUST.md).
Railway builds and deployments continue to use service-specific Dockerfiles.

For Expo, configure `EXPO_PUBLIC_CLERK_PUBLISHABLE_KEY` and use `pnpm my-expo-app start`. [`app.config.js`](../apps/my-expo-app/app.config.js) reads the public settings from the selected source. A physical device needs `CUSTOM_RAILWAY_BACKEND_URL` set to a reachable LAN or tunnel URL, rather than the device's localhost. The [mobile app directory](../apps/my-expo-app/) contains its EAS build profiles.

## Sanitized Seed Data (dev environments)

[`api/seed_db.py`](../api/seed_db.py) provides baseline contacts, settings, and non-production demo conversations. Maintainers can optionally supply reviewed conversation fixtures through a private Railway bucket. Public contributors do not need bucket access.

```bash
# Maintainer-only: export from an intentionally selected source database.
pnpm api:python -m scripts.export_seed_fixture --limit 10
# Review api/seed_fixtures/agent_conversations.json before uploading.
uv run python scripts/export_seed_fixture.py --upload-only
```

Phone/email redaction and truncation are automatic; names, addresses, and other details in free text still require human review. Keep the fixture out of Git. Avoid the one-step `--upload` option when a review has not occurred.

Seeding can download the fixture in non-production environments when `SEED_BUCKET_ENDPOINT_URL`, `SEED_BUCKET_NAME`, `SEED_BUCKET_ACCESS_KEY_ID`, and `SEED_BUCKET_SECRET_ACCESS_KEY` are configured. Use the bucket's full name from its Credentials tab. Supply these optional settings explicitly to the seed or upload process or via CI and cloud setup. The development reader has no bucket grant.
