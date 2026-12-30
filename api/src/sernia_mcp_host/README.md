# Private Sernia MCP on FastAPI

Production serves the [Sernia Capital connector](../../../apps/sernia_mcp/README.md)
at `https://mcp.serniacapital.com/mcp` on Railway’s `fastapi` service. ChatGPT
and Claude use the same URL. Deploying the API also deploys MCP.

When `SERNIA_MCP_HOSTNAME` is absent the API has no MCP listener. Railway
development uses a separate `sernia-fastmcp` service. There is no automatic
fallback if the production listener is disabled.

## One process, two hostnames

`api/index.py` starts the FastMCP session manager inside FastAPI's lifespan.
The outer ASGI dispatcher sends the entire configured host to FastMCP. That
includes `/mcp`, `/health`, discovery at the root, registration, consent,
token exchange and `/auth/callback`. API routes, cookies, CORS and FastAPI's
request tracing stay on the API side. Only the direct Host header selects the
application. Never proxy the MCP hostname through the public web app.
Keep access logs and tracing of OAuth query strings off.

Listings and showings use the same typed Python handlers as the standalone
client's HTTP endpoints. Every operation, including a confirmation, checks the
upstream Clerk OAuth token and client, verified team address and the same
validation and review rules. The endpoints remain available for the standalone
service. The API binds the Postgres knowledge service. Both callers share the
Quo contact cache, request budget and Gmail draft formatter. After a deployment
check both the API and MCP hosts. Either can fail independently.

## Local development

In a managed 1Password worktree, apply the usual local migrations. Run
`PORTFOLIO_EMBED_MCP=1 pnpm config:check api` and
`PORTFOLIO_EMBED_MCP=1 pnpm fastapi-dev`. Use the assigned API port with
`127.0.0.1` for FastAPI and `localhost` for MCP. For example, check
`http://127.0.0.1:8000/api/health` and `http://localhost:8000/health`
on the default port. The launcher selects development Clerk settings and
disables Uvicorn access logs. Browser sign-in needs the exact development
callback registered with Clerk, including the port. Unauthenticated probes
and the synthetic test below work without registering a callback.

Run `./scripts/worktree-test.sh -q api/src/tests/test_sernia_mcp_*.py`.
The rolling restart test enables the host in two fresh workers, signs in a
synthetic client and checks the in-process selection against the HTTP catalog.
In local filesystem mode it shares a synthetic workspace across both transports.
It checks direct internal email from a client without cards, leaves mixed
email and internal contact cards pending, restarts, rotates the grant, rejects
both cards and checks replay attempts. The database-mode tests in
`test_knowledge_runtime.py` verify catalog visibility and drafting.
`test_sernia_mcp_playbooks.py` covers the administrator's separate publication
card, including rechecking the current primary account, sender, revision and
base. Private documents and general instructions have no MCP publication path.
Clerk and outbound providers
are simulated. No live business data is required.

## Hosted configuration

- Use a dedicated host for the MCP origin. Set `SERNIA_MCP_HOSTNAME` to the
  bare hostname and `SERNIA_MCP_BASE_URL` to its exact HTTPS origin without
  a path or trailing slash. Keep the ordinary API domain and Railway's
  `/api/health` probe on the API listener.
- Set `FASTMCP_SERVER_AUTH_CLERK_DOMAIN`, `FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID`
  and `FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET` for the correct application.
  Clerk requires a bare hostname here. The API preview template may inherit
  a value starting with `https://` and an outdated `/api/mcp` origin. Override
  both on the isolated preview before enabling its listener.
  The client ID must equal `SERNIA_MCP_CLERK_OAUTH_CLIENT_ID`. Use a separate
  development Clerk instance and database for previews.
- Production is pinned to `mcp.serniacapital.com` and
  `clerk.serniacapital.com`. Preserve `https://mcp.serniacapital.com/mcp`,
  the existing client, secret and callback. Keep the team domain restricted
  to `serniacapital.com`. Development bearer tokens and auth bypass are
  rejected. The API owns the MCP client and routing settings directly.
  Keep the delegated mailbox, Quo lines, ClickUp workspace and Google credentials
  aligned with the API. Changes to playbooks or instructions are published
  in Team Knowledge or through the restricted playbook approval card. There is no hosted Git synchronization.
- Use [current Postgres state for rollback](STORAGE.md#production-rollback).
  The old standalone production volume has been deleted.
