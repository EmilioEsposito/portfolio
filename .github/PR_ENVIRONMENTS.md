# PR preview databases

[The preview workflow](workflows/neon_workflow.yml) manages one Neon branch per
same-repository PR. It skips `dev` → `main` and forks. Railway creates and removes
the ephemeral service environment.

## Open, reopen and synchronize

1. Check the PR is still open at the event's head commit. Find a single Railway
   environment named `portfolio-pr-<number>` or `pr-<number>`, with an optional
   suffix. Retry lookup up to six times, ten seconds apart.
2. Verify the project, ephemeral flag and FastAPI service. Clear the preview's
   database settings without triggering a deploy.
3. Resolve exactly `development` in the configured Neon project. Create
   `preview-pr-<number>` by parent ID with a snapshot of the parent's schema
   and data. Branching does not sanitize data. On reuse, verify the parent
   before extending expiration. Every setup checks the resulting branch,
   its 14-day expiration and its read-write endpoint before binding.
4. Update the FastAPI service's pooled and direct URLs, branch name, endpoint
   and PR head commit together. The normal path uses `skipDeploys=true`.
   Keep Railway's **Wait for CI** enabled. The API checks the preview binding
   before connecting or running migrations from [start.sh](../api/start.sh).
5. Apply the background automation policy and enable sleep for non-cron PR
   services. Services already deployed are redeployed if their sleep setting
   changes. In-process schedules do not run while asleep.

## Refresh and cleanup

To refresh an existing preview, run **Create/Delete Branch for Pull Request**
in GitHub Actions with its PR number from the updated workflow. This rechecks
the open head, provisions the same branch as a synchronize event, and requests
a deployment for an already deployed API. Older branch names are left alone.
A replacement starts from development and does not transfer preview edits.

If setup fails, fix the reported problem and retry the current head. Check
the branch's parent and expiration in Neon and the new deployment's status
in Railway. A failed setup does not stop a container that was already running.
Do not rerun a workflow from an older revision.

Close removes only the verified `preview-pr-<number>` child by ID. Missing
branches are harmless. Expiration bounds retention if cleanup cannot run.

## Web app in a PR environment

The web preview (`https://react-router-portfolio-pr-<PR_NUMBER>.up.railway.app/`)
serves the portfolio, Sernia's public pages at their paths, and the team's
signed-in pages at `/team`, since `/team` is served on any host outside
production. Sign-in there uses the development Clerk instance. In production the
team's pages are at `https://serniacapital.com/team` only. See
[the web app's README](../apps/web-react-router/README.md).

## Required Secrets & Variables

| Type | Name | Description |
|------|------|-------------|
| Secret | `NEON_API_KEY` | Neon API key for branch management |
| Secret | `RAILWAY_GHA_TOKEN` | Railway Account Token (not Project Token) |
| Variable | `NEON_PROJECT_ID` | Neon project ID |
| Variable | `RAILWAY_PROJECT_ID` | Railway project ID |
| Variable | `RAILWAY_FASTAPI_SERVICE_ID` | Railway FastAPI service ID |
