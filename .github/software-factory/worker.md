# Prepare

```bash
cd /workspace/portfolio
git fetch origin main:refs/remotes/origin/main
[ -f /tmp/portfolio-settings.sh ] || bash .github/software-factory/container.sh
. /tmp/portfolio-settings.sh
```

This tells Git what `origin/main` is, so that your change can be compared with it. The script installs
the versions of Node, pnpm and uv that the repository pins and all packages, and starts a test
database, in about a minute. The settings hold for one shell, so repeat the last line in each new
one. If a step fails, read the script and do what is needed. Another version of pnpm or uv can write
a lockfile differently.

To look at the app yourself, start the API on port 8765 and the web app on port 5765. They need no key:

```bash
psql "$DATABASE_URL" -c 'CREATE DATABASE portfolio_e2e'
pnpm --filter web-react-router build
cd apps/web-react-router
node test/e2e/serve.ts api > /tmp/api.log 2>&1 &
node test/e2e/serve.ts web > /tmp/web.log 2>&1 &
```

Then, in the same folder, `pnpm exec playwright cli open http://localhost:5765` opens it in the browser that
is already here. The other commands, such as `snapshot`, `click` and `screenshot`, start the same way.

# Test

- Run the backend tests that cover your change with `uv run pytest -q <test files>`. Choose a few
  files. All tests run again on the pull request, and a wide selection takes over five minutes here.
  They also build both production images there, for the API and the web app. You cannot build them
  here, because Docker Hub is blocked.
- If your change can break something that a person sees or clicks on a public page, run the browser
  tests that come closest, from `apps/web-react-router/test/e2e`. They need no key and reach nothing
  outside this container. The first lines let Playwright use the Chromium that is already here, and
  make a database. All of the tests take about three minutes:

  ```bash
  pnpm --filter web-react-router exec playwright install --dry-run chromium |
    grep -oP 'Install location: +\K.*chromium.*' | while read -r wanted; do
      [ -e "$wanted" ] || ln -s "$(ls -d "${wanted%-*}"-[0-9]* | head -1)" "$wanted"
    done
  psql "$DATABASE_URL" -c 'CREATE DATABASE portfolio_e2e'
  pnpm --filter web-react-router test:e2e showing-units.spec.ts
  ```

- If your change affects the team's pages, run the signed-in test as well. It uses the Clerk app
  "Portfolio Factory", which exists only for you, with one made-up user. The variable
  `CLERK_SECRET_KEY` holds a stand-in for the app's key, which works in a header to `api.clerk.com`.
  First let Chromium trust the certificate of this container's gateway, as
  `apps/web-react-router/README.md` describes under "Browser test". Then run:

  ```bash
  E2E_SIGNED_IN=1 pnpm --filter web-react-router test:e2e
  ```

  It opens only a few pages. To look at another one, sign in the way `team-signed-in.spec.ts` does. If
  that does not work, say so in the pull request and which page you could not check.
- If your change affects what the app sends to its AI models or reads from them, also run the tests
  that call a real model. `PORTFOLIO_OPENROUTER_API_KEY` holds a stand-in for a key that works in a
  header to `openrouter.ai`. It has a small spending limit each month, so run them once or twice:

  ```bash
  uv run pytest -q -m live api/src/tests/test_openrouter_integration.py
  ```

  Never run `-m live` without this file name, because other live tests need real accounts. If OpenRouter
  refuses the key or its limit is reached, say so in the pull request and go on.
- You have no key for ClickUp, Quo, Twilio or Google. Test what uses them with made-up answers, as the
  existing tests do, and name in the pull request what you could not try.
- After your last edit, repeat them and run `CLAUDE_CODE_REMOTE=true scripts/check.sh`. It checks
  the areas that your change touches: formatting, the web app with its tests, and the connector with
  its tests. That takes up to three minutes.
