# PR previews

The preview at `https://react-router-portfolio-pr-<number>.up.railway.app/`
serves the portfolio, showings and team routes. Use the fictional unit at
`/showings/900-01` to exercise booking. Test accounts belong to a separate
Clerk development application. Do not enter customer data or business credentials.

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
Keep diagnostic credentials in the separate, main-only `logfire-routine`
environment. PR tests run on synthetic fixtures without private bucket access.

For the API, set `PORTFOLIO_PREVIEW_MODE=isolated`, require database TLS,
set `BACKGROUND_AUTOMATION_ENABLED=false` and resolve `SHOWING_PUBLIC_BASE_URL`
from the web service's Railway public domain. Set `CUSTOM_RAILWAY_BACKEND_URL`
on web from the API's Railway private domain on port 8000. Use matching isolated
Clerk keys for both. The template has no database URL. A preview branch is
disposable. Never grant more privileges by editing its variables.
