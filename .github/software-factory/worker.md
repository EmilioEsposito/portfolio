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

  They cannot sign in. If your change affects the team's pages, look at them signed in as well.
- To sign in to the team's pages, use the Clerk app "Portfolio Factory". It exists only for you, with
  one made-up user, `user_3O0I29EYd5GaVX7ISN9ipceFosn` (factory-worker@serniacapital.com). Its
  publishable key is `pk_test_d2FybS1waGVhc2FudC0xNzk1LmNsZXJrLmFjY291bnRzLmRldiQ`. The variable
  `CLERK_SECRET_KEY` holds a stand-in for its secret key, which works in a header to `api.clerk.com`.
  So start the app with both keys, ask Clerk's API for a sign-in token for that user, and sign in with
  it. Keep all other keys made up, as `apps/web-react-router/test/e2e/setup.ts` does. If this does
  not work, say so in the pull request and which page you could not check.
- After your last edit, repeat them and run `CLAUDE_CODE_REMOTE=true scripts/check.sh`. It checks
  the areas that your change touches: formatting, the web app with its tests, and the connector with
  its tests. That takes up to three minutes.
