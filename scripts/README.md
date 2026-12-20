# Development configuration

Run `pnpm dev` (web), `pnpm fastapi-dev` (API), or `pnpm dev-with-fastapi`
(both) after `uv sync --frozen` and `pnpm install --frozen-lockfile`.
Use `config:check` to see required names and status without starting a server.

```sh
pnpm config:check          # both services
pnpm config:check api
pnpm config:check web
```

## How settings reach each service

At startup, [the launcher](dev_config.py) resolves settings for one service
and passes them to its process as environment variables. [The combined
command](dev.py) starts both services this way. Restart the launcher to pick up
changes. When adding an integration, check `API_KEYS`, `WEB_KEYS`, `LOCAL_KEYS`
and `REQUIRED` in the launcher.

**Local.** The launcher reads the [service files](../docs/DEVELOPMENT.md#install-and-configure).
It reads values literally, without writing files, running shell commands or
expanding `${...}` references.
Shell variables override local files for supported service configuration.
[Worktree provisioning](../docs/WORKTREES.md) assigns ports and a local database
per checkout. The React Router server can use private keys. Keep secrets out of
`VITE_*` variables and data returned to the browser.

**Cloud development.** In Codex cloud (`CODEX_ENVIRONMENT_ID`) and Claude remote
sessions (`CLAUDE_CODE_REMOTE=true`), the launcher reads Railway's **development**
environment for the selected service. It stops if it cannot resolve that target.
To override detection, set `DEV_CONFIG_SOURCE` to `railway` or `local`, or pass
`--source`. A Railway token on a laptop does not change the default local source.

Railway mode needs `RAILWAY_MCP_TOKEN` (an account API token with project read
access), `curl`, and HTTPS access to `backboard.railway.com`. Configure the token
in your cloud environment's secret settings, never in chat or tracked files.
The implementation uses [Railway's GraphQL API](https://docs.railway.com/integrations/api),
so no global CLI login/link state is required. Only read queries are issued.

Use the existing isolated cloud checkout unless asked to create another.
Point `DATABASE_URL` and
`DATABASE_URL_UNPOOLED` at local PostgreSQL and set `DATABASE_REQUIRE_SSL=false` when
appropriate. Railway's database URLs and ports are never imported. Railway
mode rejects non-loopback database hosts and URL queries/fragments (which can
redirect libpq connections). Local mode retains support for an explicitly
configured remote development database such as Neon.
Run this command to migrate the selected local database.

```sh
.venv/bin/python scripts/dev_config.py api migrate
```

**Railway deployments.** Each deployed service reads its own Railway variables
directly. The development launcher does not run there.

For rotation and recovery, follow the [credential playbook](../docs/credentials/README.md).
Keep private recovery files in the primary checkout's ignored `.local/credential-recovery/`.
See [custody tooling](credentials/README.md) and [incident adapters](incidents/README.md).

## Optional local web pilot

On macOS, [the pilot](https://github.com/EmilioEsposito/portfolio/issues/496)
reads the two development Clerk settings through an isolated [SDK script](onepassword_web.py).
The Keychain entry must contain a read-only token scoped to that one Environment
with no vault grants. The script checks the Environment name and discovers its ID.
Use the [service account wizard](https://www.1password.dev/service-accounts/get-started)
to grant access. Save a recovery copy in an owner-only vault outside the account's
grants. Use the SDK script's service and account names for the Keychain entry.
Keep the token out of shell history, environment files and chat. Only run trusted
code on this Mac. Other processes under the same login may also access Keychain.

```sh
PORTFOLIO_WEB_CONFIG_SOURCE=1password pnpm config:check web
PORTFOLIO_WEB_CONFIG_SOURCE=1password pnpm dev
```

The pilot ignores web dotenv files. Linked worktrees keep their assigned ports.
In the primary checkout, pass `VITE_PORT` and `BACKEND_PORT` in the shell to override defaults.
Set the same flag during provisioning to seed only ports in a new web file.
API configuration is unchanged and may still contain shared credentials.
Restart after a rotation. If a check fails, correct the grant or keys and retry.
To roll back, omit the flag in a checkout with its original web configuration.

## Development safeguards

The [Sernia Relay client](../api/src/sernia_ai/agent_messaging/README.md) accepts
only local installation settings through this launcher. It excludes the five
`AGENT_MESSAGING_*` settings from Railway imports and web processes. Local API
access logging is disabled when that client is configured to avoid recording
OAuth callback queries.

The launcher passes only allowlisted settings plus basic host paths, proxy and
CA settings. It excludes management tokens and GitHub PATs from both services
and database credentials from the web server. The API uses `.local/workspace`
for local agent files and skips GitHub workspace sync.

The launcher disables subsequent Python and Vite dotenv loads. It keeps fetched
secrets in memory, suppresses provider response bodies and redacts literal
values in server output. Redaction can miss transformed values. Treat code
running in a service as able to read that service's credentials.

Background automation defaults **off**. Production explicitly enables it through
the [automation policy](../docs/BACKGROUND_AUTOMATION.md). Manually invoked API
routes can still call real external services. Clerk webhook
verification uses `CLERK_WEBHOOK_SECRET`, returning an error when it is absent.
Set it to the signing secret for the same instance as `CLERK_SECRET_KEY`.

For missing-name diagnostics, supply the named variable in the selected source.
For Railway failures, verify the token binding, project access, and network
allowlist; do not enable verbose curl logging or dump provider responses.

Legacy admin-password credentials are no longer accepted or forwarded to the API.
Gmail watch controls and private cron routes require a nonempty `CRON_SECRET`
bearer token; unset or blank configuration denies all requests. Quo message-send
and contact-creation routes require Clerk authentication with a verified Sernia
Capital email.

## Manual checks

Run these explicitly from the repository root with development configuration:

- `python -m scripts.check_google_credentials`: validate credential loading and,
  if `TEST_DELEGATION_EMAIL` is set, construct delegated credentials.
- `python -m scripts.inspect_dbos_scheduler`: start DBOS and print its registered
  jobs. DBOS remains disabled in the application; this is a manual diagnostic.
- `uv run python -m scripts.showing_calendar_live_check --account ACCOUNT --guest GUEST`:
  through a connected showing calendar account, read free/busy once, then create and
  cancel one event whose only guest is an address in `SHOWING_TEST_EMAILS` (any other
  guest is refused). See `api/src/showing_bookings/README.md`.

These replace the former inline `__main__` checks in the corresponding service
modules. They are not part of the automated test suite.
