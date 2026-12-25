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
- After your last edit, repeat them and run `CLAUDE_CODE_REMOTE=true scripts/check.sh`. It checks
  the areas that your change touches: formatting, the web app with its tests, and the connector with
  its tests. That takes up to three minutes.
