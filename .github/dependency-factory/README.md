# Dependency factory

Every morning [this workflow](../workflows/dependency_factory.yml) fixes the routine
Dependabot alerts and lands them on `main`, which deploys them. Nobody reviews the change.
That is safe only for updates that the tests can judge, so everything else is left alone
and listed in the run's summary.

## What it lands

| Rule | Reason |
| --- | --- |
| The fix is in the same major version. For npm, `0.x` versions must keep the second number too | An override replaces the range a consumer asked for, so a larger step can break it |
| For npm, the web app uses the package | CI builds and tests the web app. Nothing in CI builds the mobile app |
| Every new version is at least 3 days old | Malicious releases are usually found and removed within days |
| No new dependency, no other package moves a major version, no new download host | These are how a bad release reaches a project |
| No vulnerable version is left in the lockfile | A resolver can keep an old copy for one Python version, which looks fixed and is not |
| The whole Tests workflow passes on the exact commit | GitHub refuses the push to `main` without the required checks |

## How a run works

1. **Plan** reads the alerts and applies the rules above.
2. **Resolve** raises the version floors in `pnpm-workspace.yaml` or `pyproject.toml` and
   regenerates the lockfiles, one package at a time. A package that breaks a rule is rolled
   back, and the others continue.
3. **Land** writes the floors again itself, repeats the checks, runs Tests on a temporary
   branch, and moves `main` to that commit. If a group fails, it starts a new run that tries
   each package alone. Then it waits for Railway to report both services.

Package managers can execute code from what they download, so they run only in the resolve
job, which cannot write. The land job accepts nothing from it except lockfiles.

It works as `github-actions[bot]`, which is not an administrator and cannot skip a required
check. It commits without a pull request, because CI on a pull request opened with the workflow
token waits for a person to approve it. The commit message lists the versions, the alerts
and the run.

## Operating it

- **Stop it:** `gh workflow disable dependency_factory.yml`
- **Undo an update:** revert the commit, then add a hold so it does not return.
- **Hold a package:** add it to `holds.json` with a date, after which it is tried again:
  `{"vite": {"until": "2027-02-01", "reason": "breaks the build"}}`
- **Run it now:** `gh workflow run dependency_factory.yml`. Add `-f packages="vite"` for one
  package, or `-f min_age_days=0` for a fix that cannot wait 3 days.
- **When an update cannot land**, it opens an issue named "Dependency factory needs help",
  assigned to the repository owner, or comments on the open one. The issue has the reason
  and a link to the run.

To include mobile packages in a change you will check yourself:

```bash
python3 .github/dependency-factory/factory.py plan --work /tmp/factory --include-mobile
python3 .github/dependency-factory/factory.py resolve --work /tmp/factory
```
