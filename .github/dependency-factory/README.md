# Dependency factory

Every morning [this workflow](../workflows/dependency_factory.yml) fixes the routine
Dependabot alerts: it opens a pull request as a bot, merges it when CI passes, and that
deploys it. Nobody reviews the change. That is safe only for updates that the tests can
judge, so everything else is left alone and listed in the run's summary.

It is a script, with no AI model. When an update needs a code change, it asks the
[factory agent](../factory-agent/README.md), whose changes get a review by a second agent. It has a
switch of its own. While that is off, those updates are left to a person.

## What it lands

| Rule | Reason |
| --- | --- |
| The fix is in the same major version. For npm, `0.x` versions must keep the second number too | An override replaces the range a consumer asked for, so a larger step can break it |
| For npm, the web app uses the package | CI builds and tests the web app. Nothing in CI builds the mobile app |
| Every new version is at least 3 days old, by the registry's date | Malicious releases are usually found and removed within days |
| Every new or changed package has the hash that npm or PyPI lists for that version, and every line of the npm lockfile is in a form that pnpm writes | A lockfile can keep a version number and point at other code |
| In the npm lockfile, each package keeps its dependencies in their major versions, or gets what npm or one of our overrides asks for. It supports the systems that npm says it does | The lockfile also decides which copy of a package loads where. A real package in the wrong place, or one that pnpm skips, can move an app to another major version |
| If our servers can install a Python package from a wheel today, the new version has wheels for them too, and the lockfile lists all of those | Without one, uv builds the package from source, with build tools that no lockfile names |
| No new dependency, and nothing moves to another major version or back to an older one | These are how a bad release, or an old vulnerability, gets in |
| No vulnerable version is left in the lockfile | A resolver can keep an old copy for one Python version, which looks fixed and is not |
| The required checks pass on the pull request | GitHub refuses the merge without them |

## How a run works

1. **Plan** reads the alerts and applies the rules above. The later jobs work on the same
   commit and check that the plan has not changed. When nothing is routine, it gives the agent one
   update that needs a new major version, the most severe first, unless its last one is still open.
   The task lists the facts of each alert, because the agent cannot open them.
2. **Resolve** raises the version floors in `pnpm-workspace.yaml` or `pyproject.toml` and
   regenerates the lockfiles, one package at a time. A package that breaks a rule is rolled
   back, and the others continue.
3. **Land** writes the floors again itself, repeats the checks against the registries and opens
   the pull request. When Tests pass, it approves and merges it. If a group fails, it closes the
   pull request and starts a new run that tries each package alone. A package that fails alone goes
   to the agent. If `main` moved, it stops and leaves the work to the next run. Then it waits for
   Railway to report both services. Tests has built both production images by then, but a build can
   still fail on Railway, which reuses layers from earlier builds. That service then keeps its old
   version.

The resolve job reads whatever the registries send, so it cannot write to the repository or to
the cache that Tests reads, and the land job treats its lockfiles as hostile. The land job
never runs a package manager.

The checks leave three gaps:

- **npm peers.** pnpm adds and drops optional peers itself, so the checks do not say whether one
  should be there. For a peer that a package did not have before, they do not check the version. In
  an agent's change, the same goes for any extra package that is already locked.
- **npm packages marked optional.** pnpm skips one that does not support our Node version, and
  the checks do not compare the marks. No package we use now would be skipped.
- **Python dependencies.** `uv.lock` also says which package needs which, and the checks do not
  compare that with PyPI. Tests installs what production gets and runs `uv pip check`. That finds a
  package that is missing or has a wrong version, unless only an extra asks for it.

Someone who controlled the resolve job could use these to pick another version that is already
locked, or to leave a package out, but not to bring in other code. The tests run on the result.

These pull requests get no preview, because nobody opens one.

## The bots

The land job acts as two GitHub Apps. The worker opens the pull request, and the reviewer approves
and merges it. It takes two because `main` needs an approval, and GitHub does not let anybody
approve their own pull request. Here, that approval means that the script's checks and the tests
passed. The factory agent uses the same two bots, and there an AI agent does the review.

The workflow's own token cannot replace them: GitHub does not count CI that it starts towards the
required checks. The Apps are not administrators, so the rules below hold for them.

1. Create two private GitHub Apps on the repository owner's account, one for each role, with no
   webhook and two repository permissions: Contents and Pull requests, both read and write. The
   reviewer never pushes, but it merges, and GitHub counts an approval only from an App that could
   push.
2. Create a GitHub environment named `factory` that only the branch `main` can use.
3. Generate a private key on each App's page, save it in that environment, and delete the file.
   As a repository secret, a workflow on any branch could read it.
   `gh secret set FACTORY_APP_PRIVATE_KEY --env factory < the-downloaded-file.pem`, and the same for
   `REVIEWER_APP_PRIVATE_KEY`.
4. Install both Apps on this repository only. GitHub offers this once an App has a key.
5. Save their client IDs as the repository variables `FACTORY_APP_CLIENT_ID` and
   `REVIEWER_APP_CLIENT_ID`. The factory stays off until both exist.

### The rules for branches

GitHub enforces these (Settings, Rules, Rulesets). The repository's administrators are exempt, so
the owner can still merge and push without anybody's approval.

| Branches | Rule | Reason |
| --- | --- | --- |
| `main` | Changes need a pull request with an approval, by an account that did not push the last commit. Files that [CODEOWNERS](../CODEOWNERS) gives to the owner need the owner's approval. A new commit cancels earlier approvals | No bot can change `main` alone |
| All, except `dev` and those that start with `factory-agent/` or `dependency-factory/` | Nobody can create, change or delete them. The reviewer bot may change `main`, but only by merging a pull request | The worker cannot merge a change that waits for the owner, or add a commit to a person's pull request |
| `dev` | It cannot be deleted or rewritten, and takes only commits with the status `sync-dev`, set by GitHub Actions | It deploys to development, which has working credentials. [The job that copies `main` there](../workflows/sync-dev.yml) sets the status |

## Operating it

- **Stop it:** `gh workflow disable dependency_factory.yml`. To stop an update that is already
  running, cancel the run before its pull request merges.
- **Undo an update:** revert the commit, then add a hold so it does not return.
- **Hold a package:** add it to `holds.json` with a date, after which it is tried again:
  `{"vite": {"until": "2027-02-01", "reason": "breaks the build"}}`. Until then, no update may
  change its version, including the update of another package.
- **Run it now:** `gh workflow run dependency_factory.yml`. Add `-f packages="npm:vite"` for one
  package, or `-f min_age_days=0` for a fix that cannot wait 3 days.
- **When an update cannot land**, it opens an issue named "Software factory needs help",
  assigned to the repository owner, or comments on the open one. The issue has the reason
  and a link to the run.

To include mobile packages in a change you will check yourself, run these commands
from the repository root. Like CI, the local factory requires Python 3.14. The
[development setup](../../docs/DEVELOPMENT.md) uses uv to select it from `.python-version`.

```bash
uv run --locked python .github/dependency-factory/factory.py plan --work /tmp/factory --include-mobile
uv run --locked python .github/dependency-factory/factory.py resolve --work /tmp/factory
```
