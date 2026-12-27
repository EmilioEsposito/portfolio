# Claude Code setup

Shared instructions, skills and checks are described in
[the agent setup guide](../.agents/README.md). This page covers what only Claude Code uses.

## Cloud environment

When `CLAUDE_CODE_REMOTE=true`, the session-start hook runs `setup_remote.sh`.
It installs the pinned tools and all packages, starts local PostgreSQL, applies
migrations and seeds non-production demo data.

The hook does not run in a session with several repositories, or in a thread of a
Claude project. There, run the same setup yourself, which takes under a minute:

```bash
bash .github/software-factory/container.sh
. /tmp/portfolio-settings.sh  # in each new shell
```

The software factory's worker uses that script too. Optional `SEED_BUCKET_*`
configuration enables private, reviewed seed fixtures; see
[development setup](../docs/DEVELOPMENT.md#sanitized-seed-data-dev-environments).

The Railway CLI is not installed; use the Railway connector for Railway
operations. The dev launchers read development keys from
[1Password](../scripts/README.md#claude-cloud-1password-startup) when the session has its token, and
otherwise from Railway with `RAILWAY_MCP_TOKEN`. PR environments are named `portfolio-pr-<number>`.
Check `/tmp/.claude_remote_setup_ran` to confirm setup completed. Start services
through the root `pnpm dev`, `pnpm fastapi-dev`, or `pnpm dev-with-fastapi` commands.

### Environment constraints

- PostgreSQL can stop during long sessions. Check `pg_isready -h localhost` and
  restart the local service if needed.
- Do not name application credentials `ANTHROPIC_API_KEY` in the cloud environment;
  it conflicts with Claude Code. `api/__init__.py` bridges `SERNIA_ANTHROPIC_API_KEY`
  inside application processes. Test collection uses dummy keys from `conftest.py`.
- Outbound PostgreSQL connections may be blocked. Use the
  [load-prod-data skill](../.agents/skills/load-prod-data/SKILL.md) for authorized,
  sanitized fixture work; do not point local tests at a hosted operational database.
- HTTPS interception can require the system CA bundle. The Google client helper
  `api/src/google/common/ca_bundle.py` bridges `SSL_CERT_FILE` for httplib2.
  uv's native-TLS option affects package downloads, not application clients.
- Quo/OpenPhone's edge may reject the cloud gateway's TLS handshake. Use the Quo
  connector for read-only investigation in that case; do not weaken app TLS checks.
- Ignored request/sensitive fixtures are absent; dependent tests must skip.
  Proxy-related Logfire export warnings can also occur.

## MCP servers and connectors

Hosted services reach local and cloud sessions through claude.ai connectors
(account-level, OAuth), not `.mcp.json`. `.mcp.json` cannot reference a connector,
so an entry for a service that has one shows up as a second server that usually
fails: header tokens are absent in GUI-launched sessions, and header-less entries
need their own OAuth grant. `.mcp.json` holds only local stdio tooling (`shadcn`).

Connect these in claude.ai → Settings → Connectors:

| Connector | Used for |
|-----------|----------|
| Logfire | Traces, SQL queries, dashboards, alerts |
| [Sernia Capital](../apps/sernia_mcp/README.md) | Workspace memory, Gmail, ClickUp, approval-gated sends |
| Quo | Contacts, messages, call transcripts |
| Neon | Database inspection and SQL (configured read-only) |
| Railway | Projects, services, deployments, logs, variables |
| cloudflare-api, Cloudflare Developer Platform | Cloudflare API search/execute; Workers, D1, KV, R2, docs search |

GitHub has no project MCP entry either; use the account's GitHub integration or
the `gh` CLI.

## Permissions and hooks

The allowlist in `settings.json` holds only narrow commands, such as the test runners and
read-only `git` and `gh` calls. In auto mode an allowed command skips the safety
classifier, so a broad entry like `Bash(gh:*)` would also wave through a merge. Leave
other commands to auto mode or a prompt. Deny rules cover what cannot be undone:
discarded work, force pushes, and secrets read into a transcript. They match the command
as written, so they stop accidents and are not a security boundary.

[PreToolUse guards](hooks/README.md) protect production and destructive operations
on Neon and Railway. Preserve them when changing tool allowlists. Allowlist entries
match MCP server names case-sensitively, and connector prefixes vary by client: the
desktop app exposes connectors under an opaque ID, so name-based rules such as
`mcp__Logfire` or `mcp__Railway__list-projects` do not apply to them there. The
guards therefore match on tool name under any server prefix.
Check current tool names and argument shapes before updating rules; renamed tools
can bypass intended matchers or unexpectedly prompt for approval.
