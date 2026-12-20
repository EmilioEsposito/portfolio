# Private Sernia MCP on FastAPI

The API image includes the local `sernia-mcp` package. With
`SERNIA_MCP_HOSTNAME` absent, the API runs unchanged and the standalone
[FastMCP service](../../../apps/sernia_mcp/README.md) owns the connector.
Deploying the image or applying the additive database migration leaves the
routing decision with the operator.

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
service. The API initializes the workspace, and both callers share a Git lock,
Quo contact cache, request budget and Gmail draft formatter. Deploying the API
now also deploys the embedded tools. A failed API deployment can interrupt all
connector operations once the route is enabled.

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
synthetic client, reads the local database, leaves a card pending, restarts,
rotates the grant, rejects the card and checks both replay attempts.
The Clerk and email boundaries are fakes. No live business data is required.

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
  rejected. Check the delegated mailbox, Quo lines, ClickUp workspace, Google
  credentials and Git identity against the standalone configuration before
  enabling traffic. The embedded server uses the API's workspace.
- Follow [state migration and rollback](STORAGE.md) **before routing traffic**.
  Keep the previous service and volume. Old issuers and approvals have their
  own lifecycles. After a grant rotates, directing traffic to a stale volume
  can invalidate working sessions or restore obsolete grants.
