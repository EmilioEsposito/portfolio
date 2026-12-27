---
name: verify
description: Confirm a change works by running this project and using the changed part, beyond the automated tests. Use before calling a user-visible web, API, or connector change done, or when asked to check or QA a change in the running app.
---

# Verify a change in the running app

Run `scripts/check.sh` first. Then exercise the changed behavior the way its user would,
including one input that should be refused, and report what you saw.

## Start the app

| Checkout | Command | Address |
| --- | --- | --- |
| Linked worktree | `./scripts/worktree-run.sh pnpm dev-with-fastapi` | `web_port` and `api_port` in `portfolio-worktree.json`, inside `git rev-parse --git-dir` |
| Cloud checkout | `./scripts/worktree-run.sh pnpm dev-with-fastapi` | web 5173, API 8100 with a 1Password token, otherwise 8000 |
| Primary checkout | `pnpm dev-with-fastapi` | web 5173, API 8000 |

Run it in the background and wait until `/api/health` on the web address returns 200,
which proves the web app, its proxy, and the API together. Startup takes about 20 seconds.
Stop only the processes you started.

- If a preview tool injects `PORT`, the API starts there while the web proxy still calls
  the worktree's API port, so every `/api` request fails. Set `PORT` to `api_port`.
- If the API refuses to start, run `pnpm config:check api`. It names missing settings.

## Stay inside test data

Local runs use development credentials for real services. The database is this checkout's
own, but Gmail, Quo, Twilio and ClickUp calls leave the machine.

- Do not approve a send, place a call, or press a button that contacts someone. Use the
  tests, which mock providers, or a stubbed sender for that step.
- Leave background automation off, and leave showings in capture mode, which records
  messages without sending them.
- PR previews hold sample data and have no delivery accounts. Apply the same limits there.
- Remove rows you added by hand.

## Check the changed part

- **Public pages** (`/`, `/showings`, `/sernia-capital`): open them in a browser at phone
  and desktop widths. Look at the console and at failed requests. A click should show
  something at once, even on a slow API.
- **Booking flow**: run the browser test, which uses capture mode and made-up keys. Its
  setup is in [the web guide](../../../apps/web-react-router/README.md#browser-test).
- **Team pages** (`/team`): look at them signed in. Push first, because the preview's API
  answers. Then run `./scripts/worktree-run.sh pnpm --filter web-react-router signed-in <PR number>`
  and follow what it prints. It needs the Clerk connector
  ([more](../../../.github/PR_ENVIRONMENTS.md#signing-in)). Without the connector, check the
  page's tests and the API routes, and say that the signed-in page was not seen.
- **API**: call the route on the API address. `/api/docs` lists them. Check that a request
  without authentication is refused where it should be.
- **Agent behavior** (prompts, tool descriptions): unit tests cannot show it. Run the
  module's evals with `pnpm api:python`, and repeat each case, since answers vary.
- **Connector** (`apps/sernia_mcp`): use the mocked development harness in
  [its guide](../../../apps/sernia_mcp/AGENTS.md#structure-and-commands).

## Report

State what you did, what appeared (with a screenshot for visual changes), the input that
was refused, and anything you could not check.
