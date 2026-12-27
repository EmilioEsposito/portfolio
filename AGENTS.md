# Repository guide

This monorepo contains eesposito.com, Sernia Capital's operations API, an Expo app, and a private MCP server. The repository is public. The README
nearest the code you are changing holds the module's design and setup.

This file and the nested `AGENTS.md` files serve every coding agent. Keep them to what
the code cannot show, give the reason with each rule, and put tool-specific setup where
[the agent setup guide](.agents/README.md) says.

## Development

- Follow [trust setup](docs/PYTHON_TRUST.md) before installing dependencies in an older
  environment; setup refuses outdated installers and CA bundles.
- Use `pnpm dev`, `pnpm fastapi-dev`, or `pnpm dev-with-fastapi`, and `pnpm api:python`
  for API scripts and evals. These launchers give each process only its own settings, so
  a direct `uv run` misses credentials. `pnpm config:check api` (or `web`) shows names
  and status without values; run it in the active checkout before reporting a missing key.
- Do not print credentials, source secret files, or modify existing `.env` files.
  Session transcripts can leak. See [how settings reach each service](scripts/README.md).
- Background automation is off locally because schedules call real integrations. Enable
  it only for intentional scheduling work; see
  [automation policy](docs/BACKGROUND_AUTOMATION.md).
- Cloud sessions already have isolated checkouts, so create extra worktrees only when
  asked. Locally, use the scripts in [the worktree guide](docs/WORKTREES.md): they track
  which database belongs to which checkout, which a manual delete would get wrong.

## Change boundaries

- Operations and evals use `PORTFOLIO_OPENROUTER_API_KEY`. The name is the same in every
  environment and only the value differs. No public page runs inference today. One that
  does needs its own capped key and request limits, because on the operations key an
  anonymous visitor could spend without a cap.
- Runtime prompts, tool docstrings, and Pydantic field descriptions change what the
  agents do. Treat an edit to one as a behavior change, never as documentation cleanup.
- Preserve authentication, recipient gates, approval flows, and private workspace
  boundaries. They are what stops an agent from messaging a real tenant unreviewed.
- Keep secrets, private memory, real names and phone numbers, and unreviewed business
  fixtures out of Git. Tests and examples use invented people and `+1 412 555 01xx`.
- Credential recovery files stay in the primary checkout's ignored
  `.local/credential-recovery/`, since a disposable worktree can be deleted. Do not
  print, source, copy, commit, or delete them. Use the
  [custody CLI](scripts/credentials/README.md) and read the
  [playbook](docs/credentials/README.md) and [incident tracker](docs/incidents/README.md)
  before recovery work.
- Mount each top-level API module in `api/index.py` at `/api/<module>`, with hyphens for
  underscores.
- `apps/sernia_mcp` has its own environment and [guide](apps/sernia_mcp/AGENTS.md).
  Production runs it [inside FastAPI](api/src/sernia_mcp_host/README.md).

## Understandable from above

The owner steers at a high level and rarely reads the code line by line. So the folders, the names and
the main diagrams should be enough to see what the system does and where each part of it is.

- Call a thing by the same name in the code, the docs, the diagrams and the interface, unless the
  nearest guide gives a reason for two names.
- Things that belong together one to one, such as a workflow and the script it runs, share a name. Where it
  reads naturally, prefer a common prefix or suffix for peers, so that they also sort together.
- If your change makes a name, a folder or a diagram misleading, correct that in the same change.
  Propose a larger reorganization on its own, and so any new name for something outside the code
  that others rely on, such as a URL or a setting.
- When the structure changes, show it before and after in the pull request.

This describes the result. How to get there is your judgment.

## Verification

A change is done when these pass and you have seen the changed behavior work:

```bash
scripts/check.sh                           # fast checks for the areas you changed
./scripts/worktree-test.sh <test paths>    # backend tests, on this worktree's test database
scripts/check.sh --full                    # everything, including the backend suite and web build
```

In a cloud session, run backend tests with `uv run pytest -q <test paths>`. If the tools or the
database are missing there, [set the container up](.claude/README.md#cloud-environment) first.
[CI](.github/workflows/tests.yml) is the full contract. For a user-visible change, follow
the [verify skill](.agents/skills/verify/SKILL.md) to run the app. Report what you ran and
what you could not check.

- Run `check.sh` at the end of a change, not after each step. It also reports code that nothing
  uses, which is normal until then, so do not delete what the next step needs.
- Mock external calls. Mark tests that reach a real provider or model `live`; they are
  excluded by default. Tests that need ignored fixtures skip when those are absent.
- Never send real SMS to external contacts from tests. Only a test that is marked `live` for this
  purpose may send one, and only to the configured internal recipients.
- Backend tests go in `api/src/tests/`, connector tests in `apps/sernia_mcp/tests/`, web
  tests in `apps/web-react-router/test/`. Pytest collects only `test_*.py`, because
  service modules contain functions named `test_*`.
- Keep pytest's session-scoped event loop: module-level asyncpg pools must not outlive
  their loop. Clear module caches in fixtures when tests reuse identifiers.
- For PydanticAI `TestModel`, override native tools with `[]`, and use `output_type=str`
  with `custom_output_text`. See `test_sernia_agent_wiring.py`.

## Code Review Rules

The worst failures here are a message or call reaching a real person without the intended
approval, one person's data shown to another, a credential or private record in this
public repository, and an anonymous visitor spending on the operations key. Treat any path to
one of these as blocking.

- Support each claim about behavior with a file and line, and name the input that fails.
- When a bug is one case of a pattern, list the other cases so they are fixed together.
- Flag a change that weakens a check: skipped tests, looser guards or allowlists in
  `.claude/`, `.codex/` or `.github/`, or a widened recipient gate.
- Flag a name, folder or diagram that the change makes misleading. Correcting one is part of the
  change, but do not ask for a reorganization that the task does not need.
- Leave out formatting, lockfiles, and anything CI already checks. Report at most five
  minor points, because each one costs another round.
- On a second review, look only at what changed since the first.

## Pull requests and deployment

Keep PRs focused. Include the validation you ran and the web preview URL:
`https://react-router-portfolio-pr-<PR_NUMBER>.up.railway.app/`.
Follow [PR environments](.github/PR_ENVIRONMENTS.md) for provisioning and cleanup.
Do not update a branch only because it is behind `main`: that reruns every check and cancels the
approval. Update it when GitHub reports a conflict, or when `main` got a new migration or lockfile
and your change has one too. The tests on `main` catch other clashes after the merge.
Merging to `main` deploys to production. Preserve service deploy configuration and
unrelated staged provider changes.

The [software factory](.github/software-factory/README.md) opens and merges routine security
updates as a bot, without a human review. Leave those updates to it, and keep its settings
strict: the tests are the only review its changes get. Updates that need a code change and
errors from production go to an AI agent, and a second one reviews its work. Its code is in
[a repository of its own](https://github.com/EmilioEsposito/software-factory), so a change to
that code belongs there. Its worker's keys come from
[a 1Password Environment of their own](scripts/README.md#software-factory-1password-environment), never
from a development one. A line without a name in `.github/CODEOWNERS` lets the bots change
those files without the owner, so add one only when the owner asks for it.
