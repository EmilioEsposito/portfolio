# Prepare

```bash
cd /workspace/portfolio
git fetch origin main:refs/remotes/origin/main
export PIP_BREAK_SYSTEM_PACKAGES=1 NODE_USE_ENV_PROXY=1 PATH=/usr/local/bin:$PATH
sh apps/sernia_mcp/trust/distrust-emsign.sh
sh apps/sernia_mcp/trust/bootstrap-pip.sh python3
python3 -m pip install -qU certifi "uv==$(grep -oPm1 'astral-sh/uv:\K[\d.]+' api/Dockerfile)"
CLAUDE_CODE_REMOTE=true CLAUDE_ENV_FILE=/tmp/settings.sh bash .claude/setup_remote.sh
. /tmp/settings.sh
```

This tells Git what `origin/main` is, so that your change can be compared with it. Then it installs
the packages and starts a test database, in about a minute. The GitHub CLI cannot be downloaded,
which does not matter. If anything else fails, read the script and do what is needed. Use the
versions of uv and pnpm that the repository pins, because another version can write a lockfile
differently.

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
