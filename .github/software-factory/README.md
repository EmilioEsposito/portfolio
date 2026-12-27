# Software factory

Two GitHub bots fix security alerts and production errors here. Their code is in a repository of its
own, [software-factory](https://github.com/EmilioEsposito/software-factory), with a guide for each
part: [routine updates](https://github.com/EmilioEsposito/software-factory/blob/main/docs/dependency_factory.md),
[the two AI agents](https://github.com/EmilioEsposito/software-factory/blob/main/docs/factory_agent.md)
and [production errors](https://github.com/EmilioEsposito/software-factory/blob/main/docs/logfire_investigate.md).
[This page](https://eesposito.com/systems/software-factory) explains the design with pictures.

What the factory has to know about this repository is here:

| File | What it says |
| --- | --- |
| [settings.toml](settings.toml) | The apps, services and folders, the packages on hold, the packages that wait for the owner, and the worker's keys |
| [worker.md](worker.md) | How the worker runs the app and the tests |
| [container.sh](container.sh) | Prepares the container of the worker, or of any cloud session |
| [reviewer.md](reviewer.md) | What the tests cover |
| [lessons.md](lessons.md) | What Emilio said about the factory's changes, and [what it became](https://github.com/EmilioEsposito/software-factory/blob/main/docs/lessons.md) |
| [prepare.sh](prepare.sh) | Which certificates a job may trust |
| [CODEOWNERS](../CODEOWNERS) | Which files the bots may change without the owner |

Four workflows start it: [every day](../workflows/dependency_factory.yml) for updates,
[twice a day](../workflows/logfire_investigate.yml) for errors,
[one for the label](../workflows/issue_task.yml) `factory` on an issue, and
[one for each task](../workflows/factory_agent.yml) of the agents. They run the newest
code on the factory's `main`, so a change there works here from the next run on. If one breaks
something, revert it there. To stay on an older version meanwhile, put its commit after the `@` in
all four.

GitHub's list of workflows shows them as `factory-agent`, `factory-dependencies`, `factory-errors` and
`factory-issues`.

## Only in this repository

- **`dev`** takes only commits with the status `sync-dev`, set by GitHub Actions, and cannot be
  deleted or rewritten. It deploys to development, which has working credentials.
  [The job that copies `main` there](../workflows/sync-dev.yml) sets the status.
- **No previews for the bots.** A preview would run an agent's code before anybody has reviewed it.
  So Railway's setting "Enable Bot PR Environments" has to stay off, and
  [tests.yml](../workflows/tests.yml) and [neon_workflow.yml](../workflows/neon_workflow.yml) leave
  out the bots' branches.
- **Keys for the worker's tests** come from a 1Password Environment that only the factory uses.
  [The 1Password guide](../../scripts/README.md#software-factory-1password-environment) says who can
  read it and how to add a key.
- **Logfire** gets the commit of each deploy, and nothing from a caller's `baggage` header. Both are
  set in [logfire_config.py](../../api/src/utils/logfire_config.py), and the factory depends on them.
- **Slack** still gets every error within minutes, from [Logfire's alerts](../../logfire/alerts/README.md).

## Operating it

| To | Do this |
| --- | --- |
| Give the agents one of your issues | Put the label `factory` on it. [Only your own issues count](https://github.com/EmilioEsposito/software-factory/blob/main/docs/issue_task.md) |
| Help when the factory is stuck | Open the issue "Factory needs help: …" that is assigned to you, and comment `retry` with what the agents should know. [More about it](https://github.com/EmilioEsposito/software-factory/blob/main/docs/needs_help.md) |
| Test the factory itself cheaply | Start [`factory-agent`](../workflows/factory_agent.yml) by hand, pick a small `model` and name every step in the task. [More about it](https://github.com/EmilioEsposito/software-factory/blob/main/docs/factory_agent.md#another-model-for-one-run) |
| Stop routine updates | `gh workflow disable dependency_factory.yml` |
| Stop the agents | `gh variable delete FACTORY_AGENTS` |
| Stop both | `gh variable delete REVIEWER_APP_CLIENT_ID` |
| Put the reviews back on Claude | Write `reviewer = "claude"` in [settings.toml](settings.toml) |
| Undo a merge | `gh pr revert <number>`, then merge that. For an update, also put the package on hold |
| Keep a package on its version | Add it to `holds` in [settings.toml](settings.toml) |
| See the errors that would come next | `gh workflow run logfire_investigate.yml -f dry_run=true` |
