# Development configuration

Run `pnpm dev` (web), `pnpm fastapi-dev` (API), or `pnpm dev-with-fastapi`
(both) after `uv sync --locked` and `pnpm install --frozen-lockfile`.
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

**Local development.** A trusted clone can select [1Password](#local-1password-startup)
once for all its worktrees. Other clones use explicit process variables filtered by
the service allowlist (`--source local`). Neither mode reads or copies dotenv files.
[Worktree provisioning](../docs/WORKTREES.md) assigns ports and a local database
per checkout. The React Router server can use private keys. Keep secrets out of
`VITE_*` variables and data returned to the browser.

**Cloud development.** In fresh Cloud shells, use `./scripts/worktree-run.sh`
for Node and pnpm commands, for example `./scripts/worktree-run.sh pnpm build`.
The wrapper selects the tools installed by setup for that command and its
children. `scripts/check.sh` does this automatically.

[Configured Codex Cloud tasks](#codex-cloud-1password-startup)
use the same development Environments as macOS, and
[configured Claude sessions](#claude-cloud-1password-startup) a part of them. Unconfigured Codex
Cloud and Claude sessions use Railway's **development** environment for the
selected service. The launcher stops if it cannot resolve that target.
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

## Codex Cloud 1Password startup

Use a dedicated read-only Cloud account with access to both development
Environments named by [the reader](onepassword_dev.py), no vaults and no vault
creation. Keep the Mac readers separate. Any repository or program in the
same task can use its raw tokens. Only bind them to trusted workspaces.

In [Codex Cloud settings](https://learn.chatgpt.com/docs/environments/cloud-environments#configure-environment-variables-and-network-secrets),
request only `PORTFOLIO_OP_SERVICE_ACCOUNT_TOKEN` from the Personal vault as
an **environment variable**. The SDK needs the actual Cloud reader token.
The backend Environment supplies the same [routing settings](#local-1password-startup)
as on the Mac. No separate JSON binding is needed.

Tasks need `CODEX_ENVIRONMENT_ID` or `CODEX_CLOUD=1`. The reader token
selects 1Password automatically. A failed read never retries with
Railway or inherited application credentials. Use the existing checkout and the local `portfolio`
Postgres database. Only `PORTFOLIO_DATABASE_URL` can override it, and only
with a loopback URL. The API defaults to port 8100 in this mode.

The locked reader uses its own Python 3.13 interpreter because its SDK publishes wheels
through 3.13. The application runs on Python 3.14. Let uv select each interpreter.
Prepare the dependencies in [Cloud setup](../.codex/setup.sh). Allow the SDK
to reach 1Password on restricted networks.

If a read-only Linux image still ships emSign G3, activate the Portfolio
CA bundle before setup and before running commands. The development wrappers
require the exact system roots minus G3, including the Cloud proxy. Point
`SSL_CERT_FILE`, `CURL_CA_BUNDLE` and `REQUESTS_CA_BUNDLE` at that PEM file
and `SSL_CERT_DIR` at an empty directory. Node's bundled and effective roots
must also pass. CI and production image checks still require a clean OS bundle.

After saving the configuration, verify both sources report `1password` with
`./scripts/worktree-run.sh pnpm config:check` and
`./scripts/worktree-run.sh pnpm config:check mcp`. Launch with
`./scripts/worktree-run.sh pnpm dev-with-fastapi` or
`./scripts/worktree-run.sh pnpm mcp-dev`. Recheck both network policies before
retiring legacy access.
To return to Railway, remove the reader binding and any legacy settings
binding from that configuration while its previous Railway access is still available.

## Claude cloud 1Password startup

Claude Code on the web uses the same launcher. Save `PORTFOLIO_OP_SERVICE_ACCOUNT_TOKEN` in the
cloud environment's settings, from a read-only account of its own with the same access as the Codex
one. Its network must reach 1Password. Without the token, Claude sessions keep using Railway.

These sessions read web pages and issues with an open network, so the launcher passes on only
[`CLAUDE_KEYS`](onepassword_dev.py): sign-in for development, the development OpenRouter key and keys
that only this app uses. ClickUp, Google, Quo and Twilio get no real key. `MADE_UP` fills in what the
API needs to start, and calls to those services fail. Test them with made-up answers.

This keeps the keys out of the app, its scripts and its logs. It is not a wall: a program that uses
the token directly can still read both Environments.

## Local 1Password startup

On macOS, [one locked SDK script](onepassword_dev.py) serves React Router,
FastAPI and the standalone MCP server. After setting up the readers below,
run this once in a trusted clone. Git shares this non-secret preference
with linked worktrees, including ones created by desktop apps.

```sh
git config --local portfolio.devConfigSource 1password
pnpm config:check            # API and web, names and status only
pnpm dev-with-fastapi        # or pnpm dev / pnpm fastapi-dev
pnpm config:check mcp
pnpm mcp-dev
pnpm api:python -m scripts.eval_escalation_context --help
```

Use `pnpm api:python` for trusted Python scripts and evals that need the
API's settings. It runs the API interpreter with the same credential filters.
Direct `uv run` commands bypass the launcher. Cloud tasks and CI ignore the
saved preference. Explicit `--source` or `DEV_CONFIG_SOURCE` overrides it.

For web alone, `PORTFOLIO_WEB_CONFIG_SOURCE=1password pnpm dev` leaves the
API on its usual source. The combined command starts both readers in parallel.

**Setup.** Use the [service account wizard](https://www.1password.dev/service-accounts/get-started)
to grant each reader access to exactly its named development Environment and
no vaults. Keep a recovery copy in an owner-only vault. Store the token as a
macOS Keychain generic password with the Environment name as the service and
`1password` as the account. Keep tokens out of shell history, files and chat.

The reader's `ENVIRONMENT` map selects the expected name and Keychain entry.
Web reads only the development Clerk pair. API and MCP share a backend reader
and receive separate allowlists. Anyone holding that token can read the full
backend Environment. Only use trusted checkouts under the same macOS login.
Keep local inference separate from deployed inference.

**Routing.** Store each name in [`API_ROUTING` and `MCP_ROUTING`](dev_config.py)
as a separate variable in `portfolio-local-backend`. The API requires
`SERNIA_TEAM_PHONE` and `TWILIO_ESCALATION_FROM_NUMBER` as E.164 strings.
Only the standalone MCP service and the local API with embedded MCP receive
the MCP routes. Update older checkouts before starting either backend because
older readers reject unfamiliar names.

The primary checkout's ignored `.local/dev-settings.json` is optional. Only
the reader's Mac-only `LOCAL_API_SETTINGS` under `api` and the `expo` section
belong there. Old routing values cannot override 1Password. Expo reads its two public
[mobile settings](../apps/my-expo-app/README.md#development) without a token.
Linked checkouts use their assigned ports and local PostgreSQL database.
The primary checkout uses the local Compose database. Set `MCP_PORT` for a
specific OAuth callback port. Scheduled work stays off and MCP requires OAuth.

**Scripts and editors.** Use `pnpm api:python -m module.name` for approved API
scripts and evals. Supply optional test destinations only to the command that
needs them. `SCRIPT_INPUTS` lists the names accepted by local Python runs.
Default tests, migrations during worktree setup and seeding need no reader.
VS Code starts the same services as the terminal. To debug a running Python
service, use **Python: Attach to local API or MCP** and pick its worker.

**Troubleshooting.** Restart after changing settings. A failed reader stops
startup. Check `pnpm config:check`, the clone preference, and the named Keychain
entry. To use explicitly supplied process variables instead, choose `--source local`
or unset the clone preference with `git config --local --unset portfolio.devConfigSource`.
Rebase older worktrees before retiring any files. [Rollout history](https://github.com/EmilioEsposito/portfolio/issues/496).

## Software factory 1Password Environment

The [software factory](../.github/software-factory/README.md) has a 1Password Environment of its own,
`portfolio-factory-worker`, separate from the development ones above. It holds the few keys that the worker, the AI agent that
writes changes, needs for its tests. `[agents.worker_keys]` in
[settings.toml](../.github/software-factory/settings.toml) lists them, each with the hosts that may
get it. Nobody else uses these keys, and none may reach a real tenant, task or mailbox. Never copy a
key from a development Environment there.

Only the factory's program on GitHub Actions reads this Environment. Its token is the secret
`OP_SERVICE_ACCOUNT_TOKEN` in the GitHub environment `factory`, and it can read nothing else. The worker
gets a stand-in for each key and is told their names. The reviewer gets neither.

To add a key:

1. Create it in an account or project for tests, with a spending limit if it can cost money. Name it
   `factory-<EXACT_VARIABLE_NAME>` at the service, such as `factory-PORTFOLIO_OPENROUTER_API_KEY`.
2. Save it in the factory's Environment first. A name in `worker_keys` that is missing there stops
   every run of the agents.
3. Then add its name and hosts to `worker_keys`, and say in
   [worker.md](../.github/software-factory/worker.md) which tests it is for.

A stand-in works only where the key is sent as it is, in a header.
[The factory's setup guide](https://github.com/EmilioEsposito/software-factory/blob/main/docs/setup.md#keys-for-the-workers-tests)
explains why, and how to set all of this up in another repository.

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

- `pnpm api:python -m scripts.check_google_credentials`: validate credential loading and,
  if `TEST_DELEGATION_EMAIL` is set, construct delegated credentials.
- `pnpm api:python -m scripts.showing_calendar_live_check --account ACCOUNT --guest GUEST`:
  through a connected showing calendar account, read free/busy once, then create and
  cancel one event whose only guest is an address in `SHOWING_TEST_EMAILS` (any other
  guest is refused). See `api/src/showing_bookings/README.md`.

These replace the former inline `__main__` checks in the corresponding service
modules. They are not part of the automated test suite.
