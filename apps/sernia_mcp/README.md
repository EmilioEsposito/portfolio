# Sernia MCP Server

HTTP [Model Context Protocol](https://modelcontextprotocol.io/) server exposing a curated subset of Sernia Capital tools to remote AI harnesses (Claude Desktop, Claude.ai custom connectors, ChatGPT, etc.).

In ChatGPT and Claude, choose **Sernia Capital**. Both connect to
`https://mcp.serniacapital.com/mcp`. The [FastAPI host](../../api/src/sernia_mcp_host/README.md)
runs [FastMCP](https://gofastmcp.com/) with Clerk OAuth and
[MCP Apps](https://modelcontextprotocol.io/extensions/apps/overview) approval
cards. The development service runs the same Python package standalone.

Sernia AI can call [shared operations in memory](../../api/src/sernia_ai/tools/README.md#in-process-mcp-tools)
inside the API process. That path has its own team identity and human review.
For HTTP clients, verified internal messages send immediately. Free-form
messages to anyone outside the team require an [approval card](#approval-cards).
The fixed reminder tool has its own eligibility rules.

## Tools

The tool surface mirrors Claude Code's `Read` / `Edit` / `Write` so models that already know that pattern transfer it cleanly. Plus a doorway tool (`sernia_context`) the model is encouraged to call first.

### Knowledge / context

| Tool | Kind | Notes |
|------|------|-------|
| `sernia_context` | catalog | Published team operating instructions, playbooks and reference URIs. |
| `read_resource(uri)` | read | Read `memory://current`, `skill://<name>/SKILL.md` or a listed `knowledge://<path>`. |
| `edit_resource(uri, old_string, new_string, replace_all=False)` | propose | Exact match against a published revision. Ambiguous edits fail unless explicitly requested. |
| `write_resource(uri, content)` | propose | Draft a full resource or new document. Return the review link to the caller. |
| `publish_playbook(revision_id)` | card | Present the administrator's own pending MCP team playbook for a decision. No changes until approval. |

`memory://current` and `skill://{name}/SKILL.md` are also exposed as native MCP resources for hosts that surface `resources/list` + `resources/read` directly (Claude Desktop, MCP Inspector). Both paths read the same files.

### Quo / OpenPhone

| Tool | Kind | Notes |
|------|------|-------|
| `quo_create_contact` | conditional | Internal company names require approval because those numbers may gain SMS access. External contacts are created immediately. |
| `quo_search_contacts` | read | Fuzzy search by name, phone, or company |
| `quo_get_thread_messages` | read | Recent SMS messages with a specific phone number |
| `quo_list_active_sms_threads` | read | Mirrors the Quo active inbox — non-'done' threads sorted by recency, with one-line snippet |
| `quo_list_tasks`, `quo_get_task` | read | Find an existing Quo task and its TK ID |
| `quo_create_task`, `quo_update_task` | write | Manage explicitly selected Quo tasks, including completion, assignment, due date, and conversation links. General task requests use ClickUp. |
| `quo_delete_task` | **card** | Review the current task title and ID before deleting it. |
| `quo_send_sms` | conditional | Sends directly to verified internal contacts and all-internal groups. External texts need a card. Mixed groups are blocked. |

### Google Workspace

| Tool | Kind | Notes |
|------|------|-------|
| `google_search_emails` | read | Gmail search syntax (`from:`, `subject:`, etc.) |
| `google_read_email` | read | Full body + headers by message ID |
| `google_send_email` | conditional | Sends directly when every address is at the internal domain. Any external address requires a card for the whole email. |
| `google_save_email_draft` | write | Saves an email in Gmail Drafts for a person to send; nothing is sent, so no card. A reply (`reply_to_message_id`) is saved in the thread it answers. `draft_id` replaces an earlier draft. Takes `cc` and `body_html`, which the send tool does not. |

### Rental listings

The Zillow lead agent draws on each unit’s listing, which includes the next
lease, ad copy, public facts and internal notes. The five MCP tools use the
same names and parameters as the Sernia agent’s tools. The API stores the
data in Postgres. In production, MCP calls the listing handlers directly.
Standalone development calls `/api/rental-listings` over HTTP. Both paths
verify the user's Clerk OAuth token and attribute changes to that person
with the source "Sernia MCP".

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
- On the API, `SERNIA_MCP_CLERK_OAUTH_CLIENT_ID` must match the MCP
  application's `FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID`. Standalone development
  also needs `SERNIA_MCP_API_BASE_URL` to enable the HTTP adapter.

### ClickUp

| Tool | Kind | Notes |
|------|------|-------|
| `clickup_search_tasks` | read | Filters + optional fuzzy text query |
| `clickup_list_members` | read | Resolve names or emails to Sernia workspace user IDs |
| `clickup_create_task` | write | Optionally supply `assignee_ids`. Omit to leave assignment to ClickUp automations. |
| `clickup_update_task` | write | Add or remove individual assignees with `add_assignee_ids` and `remove_assignee_ids`. |

## Quick start (local dev)

For [1Password startup](../../scripts/README.md#local-1password-startup), run
these commands from the repository root. The server requires development OAuth.

```bash
uv sync --project apps/sernia_mcp --locked
pnpm config:check mcp
pnpm mcp-dev
```

For standalone use, supply process variables explicitly as described in
[config.py](src/sernia_mcp/config.py). Run `uv run pytest -q -m 'not live'`
from this directory for the offline suite.

`sernia_mcp.app:app` is the ASGI application — uvicorn loads it directly. The module wires a request-logging middleware so every inbound request surfaces in Logfire.

Quo access uses `QUO_API_KEY_PORTFOLIO` from the service process. See the [credential migration and recovery steps](../../api/src/open_phone/README.md#quo-credential-configuration); the backend uses the same variable name.

### Showings

The three MCP tools match the Sernia agent's tools except for the agent's
`effect` argument. The API booking service stores tour times and reservations.
Production calls its handlers directly. Standalone development calls
`/api/showing-bookings/mcp` over HTTP. Both paths record the signed-in user
as the person who took the booking via Sernia MCP.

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
- Use the same client and adapter settings as [rental listings](#rental-listings).

### Browser-based approval testing

```bash
SERNIA_MCP_DISABLE_AUTH=true uv run fastmcp dev apps src/sernia_mcp/dev_server.py
```

Spawns an MCP server on :8000 and the FastMCP browser inspector on :8080. Choose `quo_delete_task` and enter `TKdemo` to preview the deletion card, choose `quo_send_sms` or `google_send_email` with external recipients to preview a send card, or choose `showing_book` or `showing_cancel` to preview a showing card. For `publish_playbook`, enter 32 lowercase hex digits. All these actions are mocked.

For a mock direct send, use a number beginning with `+1555` or an email at
the configured internal domain. These return a text receipt.

### Approval cards

The server checks every recipient, even for clients that cannot draw cards.
A text can go directly to a verified Quo team contact or an all-team group.
Each number must resolve to an unambiguous internal contact. Mixed internal
and external groups and cross-unit tenant groups are blocked. Email takes
one bare address per list entry. Every domain must match
`INTERNAL_EMAIL_DOMAIN` exactly for direct delivery. Internal sends return
a receipt with no approval stored. The caller still needs authorization.

`tools/approvals.py` holds the external SMS, external email, internal Quo contact
and Quo task deletion cards. The same approval app serves showing decisions
from `tools/showing_bookings.py` and playbook publication from `tools/playbooks.py`.


1. The model calls a tool for an action that needs review. The request gets a random
   single-use ID. The standalone service keeps it in memory and the embedded
   host keeps it in encrypted Postgres. The answer is a card.
2. The person clicks Approve or Reject. The card calls a confirm tool
   (`_confirm_send_sms`) with the id and the decision.
3. The confirm tool carries out the decision once. A card says "sent" only
   when the confirm tool returned; otherwise it shows the reason.

The SMS card records the recipients, units, contact IDs and routing. Confirmation
refreshes Quo and refuses changed routing or membership. If Quo cannot confirm
one part of a long text, check the thread before considering another send.

An internal contact card shows the proposed phone numbers and warns that
they may gain access to Sernia AI. Its callback is `_confirm_create_quo_contact`.
Clients with a cached tool list may need to refresh it when this callback
is added. Never put an approval switch in the model-facing arguments.

The confirm tools are marked `visibility: ["app"]`. A client that implements
MCP Apps shows such a tool to the card and never to its model, and forwards a
card's call only to a tool it was given in `tools/list`. So:

| Client | Confirm tools | When the action needs review |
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

VS Code’s **Sernia MCP Server** runs `pnpm mcp-dev` with development OAuth.
The separate **Approval Card Harness** uses mocked sends and local auth bypass.
To run that harness manually from `apps/sernia_mcp/`, use the
[browser testing instructions](#browser-based-approval-testing).

The harness command sets `SERNIA_MCP_DISABLE_AUTH=true` for that process only.
It requires a loopback `SERNIA_MCP_BASE_URL` (the default is `http://localhost:8080`)
and no Railway deployment metadata. Any Railway environment, project, service,
deployment, replica, or domain marker prevents bypass, including empty markers.
Bind local unauthenticated servers to `127.0.0.1` and do not expose them through a tunnel.

`/health` reports the active authentication mode. If the actual auth provider is
missing outside explicit local mode, it returns HTTP 503 with `status: error`.
This is a local readiness check, not a live probe of Clerk availability.

### Callback URIs — there are two; only one of them is yours to register

Source of confusion: the OAuth flow has two redirect URIs in play. Only the first one belongs in the Clerk dashboard.

**1. The MCP server's own redirect URI** — register this in Clerk OAuth Application → Authorized redirect URIs:

```
https://mcp.serniacapital.com/auth/callback   # production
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

| Environment | Railway service | Connector URL | Health probe |
| --- | --- | --- | --- |
| Production | `fastapi` | `https://mcp.serniacapital.com/mcp` | `/api/health` on the API host and `/health` on the MCP host |
| Development | `sernia-fastmcp` | `https://dev.mcp.sernia.ai/mcp` | `/health` |

Production follows `main`. Cloudflare points the dedicated MCP hostname to
the API service on Railway. That hostname selects the MCP routes and owns
OAuth discovery. Keep the connector URL on this hostname. The ordinary API
hostname does not serve MCP discovery. Development follows `dev`, builds
`apps/sernia_mcp/Dockerfile` and sleeps when idle.

### Production checks

- Follow the [host guide](../../api/src/sernia_mcp_host/README.md) for the
  API settings. The production Clerk application accepts only
  `https://mcp.serniacapital.com/auth/callback`. Use client-managed OAuth and
  the `serniacapital.com` email allowlist. Leave custom authorization headers
  unset. Never supply the development bearer token or Clerk backend admin
  key as an MCP credential.
- Verify an unsigned `POST /mcp` returns 401 without a redirect. Check that
  the protected resource is `https://mcp.serniacapital.com/mcp` and the issuer
  is `https://mcp.serniacapital.com/` including its trailing slash.
- In both clients, ask **Sernia Capital** to run `rental_listing_history` for
  a synthetic unit and `list_message_templates`. Confirm both requests reach
  `fastapi`. The old **Sernia AI** connector and `mcp.sernia.ai` are retired.
- Keep the Clerk client secret and signing salt stable. The API stores encrypted
  grants and pending cards in Postgres. Rotating the secret requires client
  reauthorization. Follow the [rollback guide](../../api/src/sernia_mcp_host/STORAGE.md#production-rollback)
  and [credential playbook](../../docs/credentials/README.md#production-mcp-routing)
  for recovery. Never route traffic to an archived issuer or restore its grants.

## Knowledge storage

The production MCP host and Sernia AI share the API's Postgres knowledge library.
An authenticated MCP request can propose a draft. The verified team
administrator can publish it at `/team/knowledge`. For their own team playbooks
drafted through MCP, they can also request a review card from this same server.
The card displays the full proposed version and the decision expires in ten
minutes. The server verifies the upstream OAuth client and fresh primary admin
identity at preview and publication. It checks the reviewed text and current
base again. Cancel keeps the draft. Clients without card support use the
review link. No in-process agent, scheduled task or static bearer can publish.
As with other cards, only use an admin connection with a client trusted to
isolate app-only decisions from its model. A client can declare support itself.

Unpublished edits and
administrator-only documents never enter the catalog. References are evidence
and carry no authority to invoke tools. Scheduled scan state and reported
observations have separate tables and cannot be edited as resources.

To create a playbook from MCP, call `write_resource` with a URI such as
`skill://review-records/SKILL.md` and its Markdown. Start with a descriptive
`# Review incoming records` heading or supply a one-line `description:` in
the opening `---` frontmatter. The admin can see the proposed description
and full body before publication. After publication, both the agent and MCP
show the description, falling back to the heading for older playbooks that
only had a slug. Read the full procedure on demand with `read_resource`.
A missing catalog entry can also mean a private document or an unpublished
draft. Check Team Knowledge as an administrator before recreating it.

Local standalone development can still use a filesystem fixture. That fallback
is for tests and development, and is independent of hosted content. The embedded
production service has no dependency on a Git checkout or a personal access token.

## Layout

```
apps/sernia_mcp/
├── pyproject.toml               # uv project (own venv, own deps)
├── railway_sernia_mcp.json      # Railway deploy config (start command, healthcheck)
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
- External free-form SMS / email sending without a card, and an approval outside the chat that would hold for unattended clients (deferred — DB-backed queue).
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
middleware applies. External free-form sends retain their approval cards.
`sernia_context` advertises the playbook, independent of writable workspace skills.

The API and server both import [the fixed policy](src/sernia_mcp/core/message_templates.py).
See the
[complete policy](../../api/src/sernia_ai/messaging/README.md) for eligibility,
channel outcomes, duplicate-send limitations, and credential dependencies.

### Quo group history

Group message history uses Quo's current `/v1/messages` participants filter and
validates `conversationId` on every message. Use repeated `participants` keys
without brackets. Conversation discovery uses unbracketed `phoneNumbers` and
scans up to 500 conversations before sorting by activity. Partial scans and
unavailable group history are labeled in tool output. No backend database is needed.
See the [Quo API changelog](https://www.quo.com/docs/mdx/api-reference/changelog).

### Drive read limits

The connector and Sernia AI use the same reader. It reads PDF files up to
25 MiB with a known size and stops after 100 pages or 8,000 characters.
Scans without extractable text need OCR elsewhere. Google Docs continue
through the document reader.

Without an A1 range, a Sheets read uses the selected tab's allocated grid,
including blank cells. Grids over 50,000 rows or 1,000,000 cells need a
smaller range. A range result must fit the same limits and the uncompressed
JSON response must fit 8 MiB. Only Sernia AI saves a conversation CSV.
A refused read produces no export. To process a large sheet, request one
range at a time and use each export before the next replaces it.

### Quo inbox scope and internal history

Inbox sweeps scan both the shared tenant-facing line and the AI Intern line,
label each conversation with its inbox, and fetch snippets from that same line.
Direct history follows the sending rules. Team contacts at `Sernia Capital LLC`
use the AI line. Leads and other external contacts use the shared line.
Thus Peppino task replies and AI-to-shared-team notifications are visible.
Pass `inbox="team"` or `inbox="ai"` to inspect a listed conversation on that
specific line, including older history on a contact’s other line.
The shared team number is a single participant even though multiple staff can
access it. A true group requires multiple recipient phone numbers. Done threads
are excluded from active lists; check direct history before reporting a gap.
