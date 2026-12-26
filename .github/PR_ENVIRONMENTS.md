# PR previews

The preview at `https://react-router-portfolio-pr-<number>.up.railway.app/`
serves the portfolio, showings and team routes. Use the fictional unit at
`/showings/900-01` to exercise booking. The team chat opens but cannot answer,
because previews have no AI key. Test accounts belong to a separate Clerk
development application. Do not enter customer data or business credentials.

## Signing in

The team's pages (`/team`) need an account in the Clerk application **Portfolio PR
Previews**. Every preview uses it, so an account made once works on all of them.
It is invite-only, so the sign-in window offers no sign-up. Keep it that way,
because anyone can open a preview.

- **People** sign in with their own `@serniacapital.com` address and the code that
  Clerk emails to it. To add someone, create a user with that address and no
  password, through the Clerk connector or in the Clerk dashboard. Each preview is
  a separate site, so each one asks again.
- **Agents** sign in as Preview Tester with a one-time link from the Clerk connector.
  Run `pnpm --filter web-react-router signed-in <number>`. It serves the checkout's
  web app on your machine with that preview's API and sample data, and prints what
  to ask the connector for.
- **Browser tests** do not sign in to a preview. They
  [mount the page with made-up data](../apps/web-react-router/README.md#browser-test). One test, which
  has to be turned on, signs in to a local server with a Clerk app of its own.

The team's pages refuse `+clerk_test` addresses, because anyone can sign in to one
with a published code. The `integration` environment has a Clerk application of its
own, so it needs its own accounts. On dev.eesposito.com the team signs in with Google.

## Provisioning

1. Railway copies the `preview-base` environment. Keep only the API and web
   service there, with private API routing, Railway-provided domains, Wait for CI,
   sleeping enabled and no branch that receives ordinary pushes. Do not duplicate
   development to rebuild it. A preview build can read its configuration before
   the application executes any code.
2. [Preview database](workflows/neon_workflow.yml) runs trusted main code for a
   same-repository PR to main, including drafts. It skips dev and forks. It
   validates the current PR, head commit, ephemeral Railway environment, source
   and API service. It never checks out PR code. [Tests](workflows/tests.yml)
   waits for the corresponding run without any provider credentials.
3. [The controller](../scripts/preview_database.py) clears stale bindings, then
   creates or reuses `preview-pr-<number>` in a separate Neon project. Its
   protected, empty default branch must be named `preview-base` and match the
   configured ID. Keep it protected so each child gets independent passwords.
   Never import operational data into this project. Verify parent, expiration
   (14 days), endpoint and URLs before binding the exact commit.
4. On startup the API checks its commit and endpoint before migrating.
   [Preview seed](../api/src/database/preview_seed.py) initializes a new database
   with a sample listing, agents and captured messages. It refuses to adopt
   existing operational rows. Keep the scheduler off, use test Turnstile and
   omit delivery accounts, admin tokens and live AI keys. Disabled placeholders
   satisfy mandatory client initialization without authorizing provider access.
5. Close deletes only the verified child by ID. Railway removes the ephemeral
   services. Expiration bounds the lifetime if cleanup cannot run.

## Refresh and recovery

For a current PR, run **Create/Delete Branch for Pull Request** from main
with its number to refresh bindings. A refresh can redeploy an existing API.
Rerun the current event's failed target workflow before rerunning its CI wait.
A failed setup does not stop an old container. A replacement database starts
empty and does not transfer preview edits. Check the new service revision,
`/api/health`, the fictional unit and signed-out team access after changes.

## Administration

Restrict the GitHub environment `preview-provisioning` to the branch `main`
only. Store `NEON_API_KEY` scoped to the preview project and `RAILWAY_GHA_TOKEN`
there. Set its variables `PREVIEW_NEON_PROJECT_ID` and `PREVIEW_NEON_PARENT_ID`.
Use the repository variables `RAILWAY_PROJECT_ID` and `RAILWAY_FASTAPI_SERVICE_ID`.
Keep diagnostic credentials in the separate, main-only `factory-logfire`
environment. PR tests run on synthetic fixtures without private bucket access.

For the API, set `PORTFOLIO_PREVIEW_MODE=isolated`, require database TLS,
set `BACKGROUND_AUTOMATION_ENABLED=false` and resolve `SHOWING_PUBLIC_BASE_URL`
from the web service's Railway public domain. Set `CUSTOM_RAILWAY_BACKEND_URL`
on web from the API's Railway private domain on port 8000. Use matching isolated
Clerk keys for both. The template has no database URL. A preview branch is
disposable. Never grant more privileges by editing its variables.

The repository Actions event policy for `.github/workflows/neon_workflow.yml`
allows only `pull_request_target` and `workflow_dispatch` for that file. GitHub
blocks target workflows in public repositories by default. Keep this exception
narrow. The controller has read-only repository permissions. It only runs code
from main and never consumes PR files, artifacts, or cache entries.

## On-demand integration testing

Use a trusted machine to authorize the exact revision before merging. Read the
diff and confirm the full SHA. Run the installed launcher outside the PR checkout.

```sh
portfolio-integration 123 --sha <reviewed-full-commit>
```

The [workflow](workflows/integration-preview.yml) verifies the signed request,
checks the PR is still open at that revision and deploys both services by SHA.
When the hold step starts, open [the integration site](https://react-router-integration.up.railway.app/showings/900-01).
The site has ten minutes for browser checks. A changed or closed PR ends the
session early. A different commit needs a new request. The controller serializes
sessions, removes both deployments and drops the disposable database. It checks
the branch ID before deletion. The database expires after two hours if cleanup
is interrupted. If a job is forcibly terminated, check for remaining services
and a stale database before starting another session.

Use a separate Railway environment named `integration` with its own Clerk test
application, `PORTFOLIO_PREVIEW_MODE=integration`, two services connected to
the repository with **no deployment triggers**, and no cron services. Configure
`INTEGRATION_ENVIRONMENT_ID` and `INTEGRATION_APPROVERS` in the main-only
provisioning environment. Keep component-specific credentials for test accounts
here only. Do not supply shared business API keys. The default uses capture mode
and sample calendars. For an isolated calendar test, register the integration
origin plus `/api/showing-bookings/calendar/callback` on a dedicated test client,
configure the showing OAuth client and a distinct token key, and set
`SHOWING_INTEGRATION_OAUTH_ENABLED=true` on this API only. A grant lasts only
as long as the run's database. Do not connect staff calendars.

Install [the request script](../scripts/request_integration.py) from trusted
main in a trusted executable location. Use a dedicated Ed25519 signing key
at `~/.ssh/portfolio_integration` or set `PORTFOLIO_INTEGRATION_SIGNING_KEY` to
its path. Register its public key as a line starting with `portfolio ` in
`INTEGRATION_APPROVERS`. Each authorized machine needs a separate key. Keep
private keys outside repositories, ordinary build sessions and diagnostic jobs.
A cloud launcher needs its own isolated environment with GitHub Actions dispatch
access. Do not put a signing key in a shared environment running arbitrary PR code.
