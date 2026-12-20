# Parallel development with worktrees

Each worktree has its own Python environment, Node dependencies, local development database,
optional test database, and API/frontend ports. The lifecycle works with repository-created
worktrees and existing Codex or Claude worktrees, including detached checkouts and external paths.

## Start a work stream

```bash
./scripts/worktree-create.sh feature-auth
# Creates .claude/worktrees/feature-auth on codex/feature-auth from freshly fetched origin/main.
# An explicit base is supported; origin/<branch> is fetched, local refs are used as-is:
./scripts/worktree-create.sh follow-up codex/existing-feature
```

Run from the main checkout **or another linked worktree**. Default creation fails if the fetch
fails, rather than silently starting from stale local main. It never includes uncommitted changes.
An existing branch or directory is an error; use the provisioner for a checkout that already exists.

```bash
./scripts/worktree-provision.sh /absolute/path/to/existing/worktree
cd /absolute/path/to/existing/worktree
./scripts/worktree-run.sh pnpm dev-with-fastapi
```

Setup prints the exact local web and API URLs. `pnpm dev` and `pnpm fastapi-dev` also work separately.
The combined launcher stops both process groups when interrupted or when either server exits.
No editor is launched and no workspace file is modified.

## Prerequisites

Run the offline trust checks in [PYTHON_TRUST.md](PYTHON_TRUST.md) before provisioning.
Old installers or custom CA bundles fail closed before dependency downloads.

- macOS or Linux, Git, Python 3.11+, `uv` **0.13.4+**, Node **22.23.4+**, and the pnpm version pinned in `package.json`.
  The create/provision/test wrappers automatically select the installed `.nvmrc` Node version
  through nvm when the inherited Node is too old. They change only the child process environment,
  never the global nvm default. If the pinned Node version is absent, run `nvm install` from the checkout first.
- On macOS, GUI-launched setup also looks in Homebrew, its libpq keg and the
  standard user uv/pnpm directories. When macOS selects Apple/Xcode Python, setup uses
  the installed Homebrew Python for the bootstrap trust check. Child processes use
  Homebrew's CA file by default and respect an explicit `SSL_CERT_FILE`. Setup checks
  the installed Python 3.11 environment before running migrations.
- Docker Desktop / Docker Compose for the existing `portfolio-postgres` service, or that local
  Postgres already running. PostgreSQL client tools (`psql`, `pg_dump`, `pg_restore`) must be on PATH
  and at least as new as the local server (currently PostgreSQL 17).
- For [1Password startup](../scripts/README.md#local-1password-startup), set the clone preference
  before provisioning. New worktrees read port and database assignments directly from Git's
  private metadata and install the standalone MCP environment too. Setup creates no dotenv files.
- With file-based startup, the main checkout's root `.env` and `apps/web-react-router/.env` hold backend and frontend
  credentials. They are copied file-to-file when the worktree files are absent. Missing files do
  not block database/dependency setup, but authenticated app features still need their keys.
  See the root README and `.env.example` for obtaining integration credentials.

The pnpm 11 workspace settings keep package overrides in `pnpm-workspace.yaml`, preserving the
committed lockfile and allowing `pnpm install --frozen-lockfile`.

## What provisioning owns

State is stored as `portfolio-worktree.json` in the checkout's **private Git directory**, alongside
`portfolio-setup.log`. It never appears in `git status` and contains no credentials. Resource names
include a readable slug and a Git metadata fingerprint, so separate Codex worktrees both named
`portfolio` cannot share a database. The recorded identity survives `git worktree move`.

| Resource | Main checkout | Linked worktree |
|---|---|---|
| API / frontend ports | 8000 / 5173 | 8000 + 10 × slot / 5173 + 10 × slot |
| Development database | Existing configuration | `portfolio_wt_<identity>` on local Postgres |
| Test database | Existing pytest behavior | `portfolio_test_wt_<identity>` via the test wrapper |
| Dependencies | Existing environments | Worktree-local `.venv` and `node_modules` |

Port allocation takes a shared lock, scans registered checkouts, includes legacy `.env`
port settings, and skips listening ports. It ignores leftover directories that have lost their
`.git` file without pruning any registrations. Assigned ports remain stable on repeat setup. Run the
provisioner before starting a newly created checkout; do not manually choose another worktree's ports.

Setup copies the **local** `portfolio` database through a consistent `pg_dump` snapshot (it never
reads the main checkout's potentially remote database URL). An absent source database or an Alembic revision absent from this branch produces a
fresh seeded database; the source is preserved. Each owned database carries an ownership comment; an existing database with the
same name but a different owner marker is refused. Migrations and the idempotent seed always run
after initial cloning and on explicit setup retries, so the source can lag the branch's schema.
Snapshot restore is transactional; failed setup remains retryable and is never marked ready.

1Password setup leaves any existing dotenv files untouched. In file mode, only missing files
are copied. Repeat file-based setup preserves custom values and rewrites the
managed database/port settings without accumulating duplicate assignments. Files are written with
mode 0600. Symlinked destination `.env` files are refused to protect the source checkout. Main `.env`
files are never changed. Local `RAILWAY_ENVIRONMENT_NAME` is cleared so cloned schedules do not
activate hosted-only jobs. Other application integrations keep their existing development behavior.

Local database management is deliberately fixed to the repository's Docker Postgres on
127.0.0.1:5432. It does not create, switch, or delete Neon branches. Use the `load-prod-data` skill
when sanitized production context is needed; PR environments continue to own their Neon lifecycle.
The standalone `apps/sernia_mcp` service retains its separate setup described in its README.

## Isolated tests

```bash
./scripts/worktree-test.sh                         # full default non-live pytest suite
./scripts/worktree-test.sh api/src/tests/test_worktrees.py
```

The wrapper creates the worktree's test database on demand, migrates/seeds it, and points both
SQLAlchemy URLs at it before pytest imports the application. Development data is left alone.
Dotenv loading is disabled for this test process and dummy AI credentials are supplied; the usual
conftest defaults cover other integrations. Run live tests through the documented explicit pytest
flow with intentionally configured credentials instead. Direct `pytest` retains its existing
behavior and uses the current database configuration; use the wrapper for worktree isolation.

Lifecycle regression tests also run without application dependencies or Postgres:

```bash
python3 -m unittest discover -s api/src/tests -p test_worktrees.py
```

## Codex and Claude

[Codex local environments](https://learn.chatgpt.com/docs/environments/local-environment) run setup
when a worktree is created. `.codex/environments/environment.toml` wires macOS setup to
`worktree-provision.sh "$CODEX_WORKTREE_PATH" --once`, provides dev/test actions, and invokes
`worktree-cleanup.sh --codex "$CODEX_WORKTREE_PATH"` before Codex removes a managed checkout.
Cleanup requires that exact variable and releases only recorded local resources; Codex owns the
Git checkout deletion. The local environment configuration follows the existing Ventures setup.
Dev and typecheck actions also use `worktree-run.sh` so the app does not inherit an incompatible Node from a login shell.

On first setup, a new checkout still sitting on local main or cached `origin/main` fetches
current `origin/main` before installing anything. That covers both agent shapes: Codex seeds a
detached checkout, which is switched to the fetched commit; the Claude desktop app and
`claude --worktree` seed a new attached branch (`claude/<name>`, `worktree-<name>`) from a cached
`origin/main` that their own throttled fetch can leave stale, and that branch is fast-forwarded.
A private `portfolio-start-ref.json` records the choice; retries never refresh again. Setup
executes the fetched provisioner if the revision changes.

Anything already in use keeps its revision: branches with commits, HEAD history, an upstream
other than main, or a published `origin/<branch>`; uncommitted changes on a branch; recorded
provisioning state; and existing local environments/dependencies. The one exception is the
`node_modules` copy the desktop app seeds into its own worktrees. A branch seeded from a local
main with unpushed commits keeps them. Worktrees from `worktree-create.sh` keep the base that
command chose. Dirty detached main seeds, ignored-file collisions, and failed fetches stop setup
instead of discarding work or using stale main. For an intentional older main revision, set
`PORTFOLIO_WORKTREE_KEEP_REF=1` on its first setup. The main checkout is never moved.

Claude's SessionStart hook, `.claude/hooks/worktree-provision.sh`, calls the same `--once`
provisioner for the session's checkout. It takes that checkout from the hook input's `cwd`:
desktop worktree sessions run hooks in the main checkout, where the provisioner would skip.
Desktop sessions load the hook from the main checkout, so pull main there after changing it.
The provisioner quietly skips the main checkout, non-Git directories, cloud sessions, temporary
`wf_*` worktrees, and completed setups. A failed run is retried next time. A per-worktree
lifecycle lock prevents setup, tests, and cleanup from running over one another. Existing cloud
bootstrap scripts remain responsible for their cloud containers.

## Audit and cleanup

```bash
python3 scripts/worktree.py audit
./scripts/worktree-remove.sh /exact/worktree/path --dry-run
./scripts/worktree-remove.sh /exact/worktree/path
```

Removal refuses the main/current checkout, Git-locked worktrees, dirty/untracked files, and
unmerged commits. It fetches the default branch before verifying merge ancestry. Names are accepted
only when unambiguous; old sibling names such as `portfolio-feature-auth` still resolve through
Git's registry. Legacy databases without ownership metadata are deliberately left alone.

For a squash merge, record the merge commit from inside the finished checkout, then clean it from
another checkout:

```bash
./scripts/worktree-remove.sh --mark <merge-commit-sha>
# From main or another checkout:
./scripts/worktree-remove.sh --eligible --dry-run
./scripts/worktree-remove.sh --eligible
```

The marker records both the verified merge commit and current worktree HEAD. Later commits or
uncommitted changes prevent cleanup. `--eligible` reports held worktrees and continues with others.
`DRY_RUN=1` is equivalent to `--dry-run`.

Cleanup preflights database ownership and active connections, and refuses listening development
ports. Stop servers first. It never terminates someone else's database connections, force-deletes
files, or drops a shared database. Database failures stop removal so ownership metadata remains
available for a retry. Git removes the checkout; the local branch is retained for recovery and can
be deleted separately after review.

## Troubleshooting

- If **OpenRouter appears unconfigured**, run `pnpm config:check api` in the affected checkout.
  Operations and evals use `PORTFOLIO_OPENROUTER_API_KEY` locally and on Railway, with
  [a different value in each environment](../api/src/utils/README.md). Public demos use
  `PUBLIC_PORTFOLIO_OPENROUTER_API_KEY`. A check asking for a local-only variable indicates
  an older revision. If the names are current, verify that provisioning finished. Existing
  worktree `.env` files do not inherit later edits to the original.
- **Node version error:** run `nvm install` if Node 22 is missing. Lifecycle wrappers and Codex actions
  activate installed Node automatically; for other pnpm commands, use `nvm use` or prefix them with
  `./scripts/worktree-run.sh`.
- **Install/migration failure:** setup prints the private log path. Inspect it locally without
  copying credentials into chats. Resolve the dependency/schema error and rerun provisioning.
- **Snapshot error:** check `pg_dump --version` against the local Postgres version. Restore runs in
  a transaction, and the next setup retries the snapshot before migrating.
- **Postgres unavailable:** start Docker Desktop, rerun setup; never substitute a remote URL.
- **Cleanup held:** save/commit work, stop the worktree's servers, or supply the verified squash
  merge commit. Do not bypass the ownership checks with `rm -rf` or `dropdb`.
