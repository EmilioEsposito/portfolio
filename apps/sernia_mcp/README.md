# Sernia MCP Server

HTTP [Model Context Protocol](https://modelcontextprotocol.io/) server exposing a curated subset of Sernia Capital tools to remote AI harnesses (Claude Desktop, Claude.ai custom connectors, ChatGPT, etc.).

Self-contained Python service, deployable as its own Railway service with separate production and development endpoints. Uses [FastMCP](https://gofastmcp.com/) with Clerk OAuth for auth and the [MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview) extension for human-in-the-loop approvals on destructive sends.

> **Design intent:** read-mostly with a small, gated surface for writes. What a write needs depends on what a mistake costs. A change that stays inside the team and can be put back (a rental listing, a task, an email draft) is saved at once; whether the person is asked first is the client's setting, not this service's. An action that reaches people outside the team or cannot be undone (an SMS, an email, a deletion) waits for a click on an Approve / Reject card. See [Approval cards](#approval-cards) for what a card does and does not guarantee.

The [optional FastAPI host](../../api/src/sernia_mcp_host/README.md) runs this
same package on a dedicated hostname with direct listing and showing calls and
durable encrypted state. The standalone service retains its HTTP adapters and
volume for the current deployment, older issuers and rollback.

## Tools

The tool surface mirrors Claude Code's `Read` / `Edit` / `Write` so models that already know that pattern transfer it cleanly. Plus a doorway tool (`sernia_context`) the model is encouraged to call first.

### Knowledge / context

| Tool | Kind | Notes |
|------|------|-------|
| `sernia_context` | doorway | Returns current `MEMORY.md` + skill list (name, URI, description). Aggressively documented as "[ALWAYS CALL THIS FIRST]". |
| `read_resource(uri)` | read | Read full content for `memory://current` or `skill://<name>/SKILL.md`. Tool form so hosts that don't surface MCP `resources/read` to the model still have a path. |
| `edit_resource(uri, old_string, new_string, replace_all=False)` | write | String-substitution edit (mirrors Claude Code's `Edit`). Whitespace-exact, atomic, fails on ambiguity unless `replace_all=True`. |
| `write_resource(uri, content)` | write | Full overwrite (mirrors Claude Code's `Write`). For new files or large rewrites. |

`memory://current` and `skill://{name}/SKILL.md` are also exposed as native MCP resources for hosts that surface `resources/list` + `resources/read` directly (Claude Desktop, MCP Inspector). Both paths read the same files.

### Quo / OpenPhone

| Tool | Kind | Notes |
|------|------|-------|
| `quo_search_contacts` | read | Fuzzy search by name, phone, or company |
| `quo_get_thread_messages` | read | Recent SMS messages with a specific phone number |
| `quo_list_active_sms_threads` | read | Mirrors the Quo active inbox — non-'done' threads sorted by recency, with one-line snippet |
| `quo_list_tasks`, `quo_get_task` | read | Find an existing Quo task and its TK ID |
| `quo_create_task`, `quo_update_task` | write | Manage explicitly selected Quo tasks, including completion, assignment, due date, and conversation links. General task requests use ClickUp. |
| `quo_delete_task` | **card** | Review the current task title and ID before deleting it. |
| `quo_send_sms` | **card** | Returns Approve/Reject card. No send without click. |

### Google Workspace

| Tool | Kind | Notes |
|------|------|-------|
| `google_search_emails` | read | Gmail search syntax (`from:`, `subject:`, etc.) |
| `google_read_email` | read | Full body + headers by message ID |
| `google_send_email` | **card** | Returns Approve/Reject card. No send without click. |
| `google_save_email_draft` | write | Saves an email in Gmail Drafts for a person to send; nothing is sent, so no card. A reply (`reply_to_message_id`) is saved in the thread it answers. `draft_id` replaces an earlier draft. Takes `cc` and `body_html`, which the send tool does not. |

### Rental listings

The same five tools and parameter names as the Sernia agent's. Each unit's listing (the next lease on offer, the Zillow ad's description, public facts, internal
notes) is what the Zillow lead agent answers leads from. The data lives in
the API's database, which this service does not reach: the tools call
`/api/rental-listings` with the signed-in user's own Clerk OAuth token, and
the API records each change under that person's name with the source
"Sernia MCP".

| Tool | Kind | Notes |
|------|------|-------|
| `rental_listings_read` | read | Every listing and the showing rules |
| `rental_listing_history` | read | Changes, newest first, with who and from where |
| `rental_listing_zillow_ad_read` | read | A unit's live Zillow ad beside its listing on file, to propose changes from. The API reads the ad (`GET /api/rental-listings/zillow-ad/{unit}`, through Jina Reader); this service never calls Zillow |
| `rental_listing_update` | write | Changes a listing, or adds one, including `listing_description` (the Zillow ad's description as published; public facts add to it or correct it). Saved at once; the answer lists each change and the listing as it now reads |
| `showing_rules_update` | write | The showing window and blackout dates. Saved at once |

- **No card.** Every change is saved when the tool is called. The Sernia
  agent's rule is different on purpose: it can run with nobody watching, so
  its changes to free text wait for a person in the team app. A call here
  comes from a person's own chat, and whether they are asked first is the
  client's setting: Claude asks before a tool set to "Always ask" in the
  connector's settings, and in its default Auto mode may save without asking.
  The tools carry `readOnlyHint` so a client can tell a read from a save.
- What protects a listing: the API's checks refuse a phone number, email
  address, link or access code in a fact or note; the history keeps every
  earlier state under the user's name, so a change can be put back; and the
  tool descriptions tell the model to ask before saving a unit the person did
  not name, or anything read from a Zillow ad.
- A save sends the listing as it was read. If someone changed it in between,
  the API refuses the save and nothing is overwritten.
- An off-market date that cancels booked showings is refused: saving it texts
  the people booked, and only the Rental Listings screen collects a person's
  confirmation of that.
- Configuration: `SERNIA_MCP_API_BASE_URL` on this service (empty turns the
  tools off), and `SERNIA_MCP_CLERK_OAUTH_CLIENT_ID` on the API, set to this
  service's `FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID`. Without the second, the
  API refuses the tools' calls.

### ClickUp

| Tool | Kind | Notes |
|------|------|-------|
| `clickup_search_tasks` | read | Filters + optional fuzzy text query |
| `clickup_list_members` | read | Resolve names or emails to Sernia workspace user IDs |
| `clickup_create_task` | write | Optionally supply `assignee_ids`. Omit to leave assignment to ClickUp automations. |
| `clickup_update_task` | write | Add or remove individual assignees with `add_assignee_ids` and `remove_assignee_ids`. |

## Quick start (local dev)

For [local 1Password startup](../../scripts/README.md#local-1password-startup),
install this service's dependencies with `uv sync --locked` here, then run
`pnpm mcp-dev` from the repository root. The file-based commands below remain available.

```bash
cd apps/sernia_mcp
uv sync                                                          # creates .venv and installs deps
cp .env.example .env                                             # fill in API keys as needed
uv run pytest -v                                                 # full test suite (no network)
SERNIA_MCP_DISABLE_AUTH=true uv run uvicorn sernia_mcp.app:app --host 127.0.0.1 --port 8080  # http://localhost:8080/mcp
```

`sernia_mcp.app:app` is the ASGI application — uvicorn loads it directly. The module wires a request-logging middleware so every inbound request surfaces in Logfire.

Quo access uses `QUO_API_KEY_PORTFOLIO` in this service's own `.env` or process
environment. See the [credential migration and recovery steps](../../api/src/open_phone/README.md#quo-credential-configuration); the backend uses the same variable name.

### Showings

The same three tools and parameter names as the Sernia agent's, minus its
`effect` argument. Tour times and booked showings live in the API's booking
service: the tools call `/api/showing-bookings/mcp` with the signed-in user's
Clerk OAuth token, and a booking is recorded as taken by that person "(via
Sernia MCP)".

| Tool | Kind | Notes |
|------|------|-------|
| `showings_read` | read | Each unit's booking link or why it has none, its open times, the showings booked in the next 14 days with who is in them, and how each agent's calendar was read. With `zillow_thread_id`, the thread's own links and showings (the first read saves the thread's link token). The same document as the agent's read |
| `showing_book` | **card** | Books a person into one of a unit's open times, as the Booking settings tab's Add a booking does |
| `showing_cancel` | **card** | Cancels a whole showing, or removes one person with `attendee_id` |

- **A card for both writes.** A booking or cancellation texts and invites
  people outside the team and changes the host's calendar, so it waits for
  Approve. The card shows one paragraph, what the click does and who is told,
  written by the API (`api/src/showing_bookings/effects.py`), the same text
  the agent's approval card shows.
- On Approve the paragraph goes back with the request. If it no longer holds
  (someone took the time, a person left), the API does nothing and the card
  shows the reason with what it would do now; ask for a new card.
- No tool for another host or for who came, in either harness: a person does
  those on the Booking settings tab. To move someone, book the new time, then
  remove them from the old showing.
- Configuration is the rental listing tools': `SERNIA_MCP_API_BASE_URL` here,
  `SERNIA_MCP_CLERK_OAUTH_CLIENT_ID` on the API.

### Browser-based approval testing

```bash
SERNIA_MCP_DISABLE_AUTH=true uv run fastmcp dev apps src/sernia_mcp/dev_server.py
```

Spawns an MCP server on :8000 and the FastMCP browser inspector on :8080. Choose `quo_delete_task` and enter `TKdemo` to preview the deletion card, choose `quo_send_sms` or `google_send_email` to preview a send, or choose `showing_book` or `showing_cancel` to preview a showing card. The harness mocks task lookups, deletions, sends and the showing API.

### Approval cards

`tools/approvals.py` holds the SMS, email and Quo task deletion cards, and
`tools/showing_bookings.py` the booking and cancellation cards, on the same
approval app:

1. The model calls an entry tool (`quo_send_sms`). The request gets a random
   single-use ID. The standalone service keeps it in memory and the embedded
   host keeps it in encrypted Postgres. The answer is a card.
2. The person clicks Approve or Reject. The card calls a confirm tool
   (`_confirm_send_sms`) with the id and the decision.
3. The confirm tool carries out the decision once. A card says "sent" only
   when the confirm tool returned; otherwise it shows the reason.

The confirm tools are marked `visibility: ["app"]`. A client that implements
MCP Apps shows such a tool to the card and never to its model, and forwards a
card's call only to a tool it was given in `tools/list`. So:

| Client | Confirm tools | Entry tools |
|---|---|---|
| Declares the MCP Apps extension (Claude on the web, desktop, phone) | Listed | Queue the request and return the card |
| Any other | Not listed | Refuse, and queue nothing |

A confirm tool does nothing without a request an entry tool queued: it needs
that request's random id, which only the card holds, and the same signed-in
user who asked. A call to one is therefore not checked against the client a
second time, so a forwarded click is never lost to that check.

The check reads what the client declared on the request itself, which the
2026-07-28 protocol carries on every request. This service is stateless, so
an older client, which declares once when it connects, is treated as one that
cannot show a card. Every production client seen so far speaks 2026-07-28.

What a card guarantees: single use, a 10-minute life, the same signed-in
user, and the deterministic recipient checks. What it does not:
a client that declares the extension and then hands the confirm tools to its
model could approve its own request. Keeping the model away from them is the
client's job. An action that must hold against that needs an approval outside
the chat, which this service does not have.

From the FastMCP 4 upgrade until November 27, 2026 the confirm tools were
left out of `tools/list` for every client, so the client had nothing to
forward a click to and no Approve reached the server. `test_approvals.py`
now asserts that every button on every card calls a listed tool. No test can
show that a particular client draws the card and forwards the click: check
that with a real click (Reject is enough, and sends nothing) and the
service's logs after any FastMCP, protocol or client change.

## Security model

There are **two distinct gates** every request has to pass:

| Layer | Concern | Where it's enforced |
|------|---------|---------------------|
| **Authentication** — *who are you?* | Validates a bearer token issued by Clerk's OAuth flow | FastMCP `ClerkProvider` (token introspection + userinfo against Clerk) |
| **Authorization** — *should you be allowed?* | Rejects authenticated users whose email isn't on a domain allowlist | FastMCP `AuthMiddleware(auth=require_allowed_email_domain)` in `src/sernia_mcp/auth.py` |

A valid Clerk token alone is **not** sufficient to use this server. Clerk's authentication confirms the user signed in successfully, but anyone with a Clerk account on the same instance (e.g. someone who signed up to the public-facing portfolio site) would otherwise be accepted. The authorization layer enforces the actual policy: only emails ending in a domain on `SERNIA_MCP_ALLOWED_EMAIL_DOMAINS` (defaults to `serniacapital.com`) can list or call tools.

If the token has no `email` claim, has a malformed email, or has a domain not on the allowlist, the middleware raises `AuthorizationError` and the request is rejected before the handler runs. See `tests/test_auth.py` for the exact behavior.

### Defense in depth: also restrict at Clerk

The server-side allowlist is the *load-bearing* check, but there is also a Clerk-level allowlist restriction:

Clerk dashboard → **Configure** → **Protect** → **Restrictions** → Allowlist → add `*@serniacapital.com`.
* [Dev restriction](https://dashboard.clerk.com/apps/app_2tB8mbwLmtpZMrbmUza8TZKjPF3/instances/ins_2tB8mbJMmpJmKnswXgPYuFQXzG7/protect/restrictions/allowlist)
* [Prod restriction](https://dashboard.clerk.com/apps/app_2tB8mbwLmtpZMrbmUza8TZKjPF3/instances/ins_2tDOhx9crrQuKdrgeXgUufiAQ32/protect/restrictions/allowlist)

Two layers because: (a) Clerk's UI restrictions can be bypassed by misconfiguration, and (b) the server-side check is the one your code controls and tests guard.

### What's NOT enforced

- **Per-user permissions** within the Sernia organization. Today, every allowed user has full access to every tool. If/when team-level scoping becomes a need, extend `require_allowed_email_domain` into a richer policy or use Clerk's organization/role claims.
- **Rate limiting / abuse protection.** The bearer model assumes a small set of trusted users.
- **Audit logging** beyond Logfire spans. Every `tools/call` is captured in Logfire with the full span tree, so search by user email there if you need a per-user audit trail.

## Auth — Clerk OAuth

Claude Desktop / Claude.ai custom connectors require OAuth 2.1 with Dynamic Client Registration (RFC 7591). The four-var Clerk integration handles all of it:

```bash
FASTMCP_SERVER_AUTH_CLERK_DOMAIN=your-instance.clerk.accounts.dev
FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID=<from Clerk OAuth app>
FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET=<from Clerk OAuth app>
SERNIA_MCP_BASE_URL=https://mcp.serniacapital.com
```

Authentication is required by default. Missing authentication or partial Clerk
configuration fails startup before the HTTP app is constructed. A partially
configured Clerk integration cannot fall back to the development bearer path.
Whitespace-only values count as missing; configured bearer tokens shorter than
32 characters also fail startup. Production accepts Clerk OAuth only.

### Local-dev auth bypass

For local exploration with the MCP Inspector or curl, set:

```bash
SERNIA_MCP_DISABLE_AUTH=true
```

This explicitly enables unauthenticated mode even when Clerk is configured.
It requires a loopback `SERNIA_MCP_BASE_URL` (the default is `http://localhost:8080`)
and no Railway deployment metadata. Any Railway environment, project, service,
deployment, replica, or domain marker prevents bypass, including empty markers.
Bind local unauthenticated servers to `127.0.0.1` and do not expose them through a tunnel.
The VS Code "Sernia MCP Server" launcher sets the flag automatically.

`/health` reports the active authentication mode. If the actual auth provider is
missing outside explicit local mode, it returns HTTP 503 with `status: error`.
This is a local readiness check, not a live probe of Clerk availability.

### Callback URIs — there are two; only one of them is yours to register

Source of confusion: the OAuth flow has two redirect URIs in play. Only the first one belongs in the Clerk dashboard.

**1. The MCP server's own redirect URI** — register this in Clerk OAuth Application → Authorized redirect URIs:

```
https://mcp.serniacapital.com/auth/callback   # production
https://sernia-fastmcp-production.up.railway.app/auth/callback  # existing production clients
https://dev.mcp.sernia.ai/auth/callback       # dev environment
http://localhost:8080/auth/callback           # local, only if testing the full OAuth flow
```

Keep production and development callbacks in their respective Clerk applications.
These are FastMCP's `ClerkProvider` callback — Clerk redirects here after the user signs in, and the provider then hands the auth code back to the MCP client. The path `/auth/callback` is hardcoded by `ClerkProvider`; change it by changing `SERNIA_MCP_BASE_URL`, not the path.

**2. The MCP client's redirect URI** — *don't register this manually*.

FastMCP validates the client's callback against its fetched Client ID Metadata Document (CIMD),
or against its Dynamic Client Registration (DCR) at our `/register` endpoint. The proxy's consent
screen displays that address. The client is registered with FastMCP, not with Clerk.

CIMD is explicitly enabled in both Clerk-only and Clerk-plus-bearer modes. FastMCP 4.1.3
advertises `client_id_metadata_document_supported: true` plus `none` and `private_key_jwt` in
`token_endpoint_auth_methods_supported`; Claude needs `none` before selecting CIMD. It also
advertises RFC 9207 issuer identification and includes the exact issuer in authorization
success/error redirects. ChatGPT can therefore select its stable CIMD client identity and
callback. Signed assertions, PKCE and callback validation remain enforced. Existing
DCR clients keep working. Internal bearer authentication and the email-domain allowlist still
apply as before.

There is no server-wide callback allowlist to update. Claude's hosted callback is
`https://claude.ai/api/mcp/auth_callback`; Claude Code uses a loopback callback with a varying port.
ChatGPT uses either `https://chatgpt.com/connector_platform_oauth_redirect` or an exact
`https://chatgpt.com/connector/oauth/{callback_id}` URL. Each must match its client's published
metadata or registration; adding these client callbacks to Clerk is unnecessary.

If a client document returns HTTP 404, the server cannot validate that client. Reconnect
after refreshing discovery and check the actual document URL and bounded server logs;
do not manually register an unverified client or substitute another document.

For a failure after Clerk returns, look for `OAuth token failure` in the server logs.
The `/token` middleware reports only HTTP status and fixed error categories, such as
`missing_assertion`, `invalid_assertion`, `pkce` or `redirect_uri`; it never logs request
payloads, credentials or raw OAuth error descriptions. A successful Clerk callback
followed by a token-exchange rejection is a different stage from Clerk redirect validation.
The MCP service consumes its own `LOGFIRE_TOKEN` deployment variable; rotating only
the FastAPI service's copy does not restore MCP telemetry.

Sources checked October 22, 2026: [Claude authentication](https://claude.com/docs/connectors/building/authentication),
[OpenAI authentication](https://developers.openai.com/plugins/build/auth), and
[FastMCP 4.1.3](https://github.com/PrefectHQ/fastmcp/releases/tag/v4.1.3).

### Connecting Claude Desktop / Claude.ai

1. Settings → Connectors → **Add custom connector**.
2. URL: `https://mcp.serniacapital.com/mcp` (or `https://dev.mcp.sernia.ai/mcp` for dev). **No trailing slash** — Claude posts to the no-slash form, and the server mounts there directly to avoid a 307 redirect that drops the bearer header.
3. Leave the optional OAuth Client ID / Secret fields blank — the server advertises CIMD and retains DCR for older clients.
4. Click Add. Claude opens Clerk's hosted sign-in; sign in with your @serniacapital.com Google account; Clerk redirects back; Claude now has a token.

### Verifying OAuth metadata is live

```bash
curl https://mcp.serniacapital.com/.well-known/oauth-protected-resource/mcp | jq .
# Should return JSON with: resource, authorization_servers, scopes_supported, ...
```

## Deployment (Railway)

The `sernia-fastmcp` service has separate production and development instances.
Both build `apps/sernia_mcp/Dockerfile` with root directory `/apps/sernia_mcp`.
Production follows `main`; development follows `dev`. Health checks use `/health`.

| Environment | Canonical MCP endpoint | Idle behavior |
| --- | --- | --- |
| Production | `https://mcp.serniacapital.com/mcp` | Always on |
| Development | `https://dev.mcp.sernia.ai/mcp` | Railway sleep enabled |

### Production hostname migration

Railway terminates TLS for `mcp.serniacapital.com` and forwards requests to port 8080.
Cloudflare holds the DNS-only routing CNAME and Railway ownership TXT record. Set
`SERNIA_MCP_BASE_URL=https://mcp.serniacapital.com` only after both Clerk
callbacks are registered and the dual-host release is deployed. In production
this activates two OAuth providers on one stateless server. The original
Railway URL retains its issuer, audience, signing key and encrypted store.
The existing `mcp.sernia.ai` alias still advertises Railway. The new issuer
uses a distinct, stable FastMCP key derivation salt so registrations, codes
and refresh tokens stay separate. Preserve this salt when retiring legacy routing.

For each issuer, verify that `POST /mcp` returns a direct 401 without a token,
that the advertised resource URL ends in `/mcp` on the same host, and that
the authorization server's issuer includes the trailing slash. Reauthorize
ChatGPT and Claude against the new URL. Where a client locks the URL, connect
a replacement before retiring its original entry. Check a read-only tool and
any saved references to the old connector ID before removing it. Keep both
callbacks and the existing volume until all dependent clients have migrated.
Rolling the base URL back to Railway restores the previous single issuer and
interrupts new connections, so keep the dual-host build for normal rollbacks.

Production is OAuth-only, with a separate confidential Clerk OAuth application in
the production Clerk instance. Its callback is the canonical base URL plus
`/auth/callback`; `serniacapital.com` is the exact allowed email domain. Do not deliver
the backend Clerk admin key or the development internal bearer token to production.
Use client-managed OAuth for the production URL. Leave Authorization headers unset. Development remains available for
explicit testing; do not configure background clients to poll it unnecessarily.

A dedicated production volume is mounted at `/data`. Set `FASTMCP_HOME=/data/fastmcp`
and `SERNIA_MCP_WORKSPACE_PATH=/data/workspace`. The encrypted OAuth store must survive
redeployments, and must not be copied from development. Its directories are 0700 and
files are 0600. The production start command sets a private umask before uvicorn:

```sh
sh -c 'umask 077; exec uvicorn sernia_mcp.app:app --host 0.0.0.0 --port "${PORT:-8080}"'
```

Keep the Clerk client secret stable across ordinary deployments: FastMCP derives
its signing and storage keys from it. Deliberate rotation requires a new recovery
cycle and client reauthorization. Credential capture/delivery belongs in the
[credential playbook](../../docs/credentials/README.md), not in checked-in values.

### Single source of MCP truth

The old `/api/mcp` mount on the FastAPI monorepo (`api/src/sernia_mcp/` + `api/src/tool_core/`) was removed in the same change that introduced this service — the standalone service is the MCP listener in each environment. The React Router OAuth-metadata proxy hack that supported the nested mount is also gone.

## Workspace storage

`MEMORY.md` and `skills/<name>/SKILL.md` live in `SERNIA_MCP_WORKSPACE_PATH`, which is **git-backed** to the private `EmilioEsposito/sernia-knowledge` repo. Both this service AND the Sernia AI agent (in `api/`) clone, pull, and push to the same repo, so edits flow between them transparently.

- **At startup** — `app.py` wraps the FastMCP lifespan to call `ensure_repo(WORKSPACE_PATH)`: clones if empty, pulls otherwise. Failures are logged but never crash the server.
- **After every `edit_resource` / `write_resource`** — a fire-and-forget `commit_and_push` task pushes the change. Lock-serialized within the process.
- **No PAT, no sync** — without `GITHUB_EMILIO_PERSONAL_WRITE_PAT`, both sides no-op. Tests run that way; local dev can too. Production must always have the PAT set or the workspace becomes ephemeral on each Railway redeploy.

## Layout

```
apps/sernia_mcp/
├── pyproject.toml               # uv project (own venv, own deps)
├── railway_sernia_mcp.json      # Railway deploy config (start command, healthcheck)
├── .env.example
├── src/sernia_mcp/
│   ├── app.py                   # ASGI entrypoint (uvicorn loads this); wires git_sync lifespan + request-log middleware
│   ├── server.py                # FastMCP instance + Clerk auth + email-domain authz + Logfire config + /health + /icon.png
│   ├── auth.py                  # SerniaAuthMiddleware: email-domain check + bypasses for ui:// resources and hashed app tools
│   ├── dev_server.py            # Browser-testable approval-flow harness (mocked sends)
│   ├── config.py                # Env-driven constants
│   ├── identity.py              # Acting-user resolver (POC: single user via SERNIA_MCP_DEFAULT_USER)
│   ├── static/icon.png          # Server icon advertised at MCP-level + served at /icon.png
│   ├── clients/                 # Vendored upstream HTTP clients (sync points documented in AGENTS.md)
│   │   ├── google_auth.py       #   service-account delegated creds
│   │   ├── gmail.py             #   Gmail v1 API helpers
│   │   ├── quo.py               #   OpenPhone API helpers
│   │   ├── git_sync.py          #   git clone/pull/commit/push for the workspace repo
│   │   └── _fuzzy.py            #   Fuzzy filter for contact / task search
│   ├── core/                    # Harness-agnostic async tool functions
│   │   ├── skills.py            #   list_skills, read/write skill + memory, frontmatter parsing
│   │   ├── google/gmail.py
│   │   ├── quo/{contacts,send_sms}.py
│   │   ├── clickup/tasks.py
│   │   ├── errors.py
│   │   └── types.py
│   └── tools/                   # @mcp.tool wrappers + approvals app
│       ├── context.py           #   sernia_context, read_resource, edit_resource, write_resource + memory:// & skill:// resources
│       ├── google.py
│       ├── quo.py
│       ├── clickup.py
│       └── approvals.py         #   Approve / Reject cards: SMS, email, Quo task deletion
└── tests/                       # uv run pytest -v  (80 tests at last count)
    ├── test_smoke.py            #   Imports + expected tool registration
    ├── test_context.py          #   Doorway, resources, edit/write_resource (Edit-style + Write-style)
    ├── test_approvals.py        #   Cards: a click reaches a listed tool and decides once
    ├── test_auth.py             #   Email-domain check + ui:// bypass + hashed-app-tool bypass
    ├── test_disable_auth.py     #   SERNIA_MCP_DISABLE_AUTH flag + Railway boot guard
    ├── test_http_app.py         #   ASGI lifespan + /mcp /health /icon.png
    ├── test_git_sync_wiring.py  #   ensure_repo on startup + commit_and_push after writes
    └── test_quo_active_threads.py  # Mocked OpenPhone API integration
```

## Out of scope (v1)

- Feature parity with the Sernia AI agent (deliberately a smaller surface — `mass_text_tenants`, scheduling, Calendar, Drive, DB search, Python sandbox all live in `api/src/sernia_ai/` for now).
- External SMS / email sending without a card, and an approval outside the chat that would hold for unattended clients (deferred — DB-backed queue).
- Calendar / Drive **write** tools (deferred; read-only for now).
- Per-user / per-tool authorization (today: email-domain allowlist gates *all* tools uniformly; per-tool roles or org-level scoping not modeled).

## See also

- [`AGENTS.md`](AGENTS.md) — AI-assisted-development guide for this service.
- [FastMCP docs](https://gofastmcp.com/) — refresh once per session for new features.

## Fixed external reminders without HITL

`list_message_templates` lists deployed approved messages and usage guidance.
`send_templated_message(template_id, contact_id, delivery)` supports `sms`, `email`,
or `both`, with a fresh Quo contact lookup and server-side lease-date validation.
The API's Scheduled Checks job already sends `lease_end_mail_forwarding` by SMS
for active leases ending within 21 days. Check Quo history first and avoid
duplicating it. This standalone service does not schedule reminders.
Email uses `all@serniacapital.com`; SMS uses `QUO_SHARED_EXTERNAL_PHONE_ID`.
No model-controlled wording, sender, attachments, or headers. The regular auth
middleware applies; ordinary free-form sends retain their approval cards.
`sernia_context` advertises the playbook, independent of writable workspace skills.

The policy is vendored from `api/src/sernia_ai/messaging/templates.py`; keep
`src/sernia_mcp/core/message_templates.py` byte-identical. See the
[complete policy](../../api/src/sernia_ai/messaging/README.md) for eligibility,
channel outcomes, duplicate-send limitations, and credential dependencies.

### Quo group history

Group message history uses Quo's current `/v1/messages` participants filter and
validates `conversationId` on every message. Use repeated `participants` keys
without brackets. Conversation discovery uses unbracketed `phoneNumbers` and
scans up to 500 conversations before sorting by activity. Partial scans and
unavailable group history are labeled in tool output. No backend database is needed.
See the [Quo API changelog](https://www.quo.com/docs/mdx/api-reference/changelog).

### Quo inbox scope and internal history

Inbox sweeps scan both the shared tenant-facing line and the AI Intern line,
label each conversation with its inbox, and fetch snippets from that same line.
Direct history uses the sending convention: contacts whose company is
`Sernia Capital LLC` use the AI line; other contacts use the shared line.
Thus Peppino task replies and AI-to-shared-team notifications are visible.
Pass `inbox="team"` or `inbox="ai"` to inspect a listed conversation on that
specific line, including older history on a contact’s other line.
The shared team number is a single participant even though multiple staff can
access it. A true group requires multiple recipient phone numbers. Done threads
are excluded from active lists; check direct history before reporting a gap.
