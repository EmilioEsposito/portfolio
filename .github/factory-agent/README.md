# Factory agent

[This workflow](../workflows/factory_agent.yml) gives one task to an AI agent and opens the
result as a pull request for a person to review. The
[dependency factory](../dependency-factory/README.md) sends it updates that need a code change.
You can also start it with any task you like.

```mermaid
flowchart LR
  deps[Dependency factory] -- title and task --> work
  person[A person] -- title and task --> work
  work[<b>work</b> job<br>on GitHub] -- starts and waits --> agent[<b>Agent</b><br>in a container at Anthropic]
  agent -- patch and summary --> work
  work --> open{<b>open</b> job<br>checks the patch}
  open -- fine --> pull[Pull request<br>for the owner to review]
  open -- refused, or no patch --> issue[Issue that says why]
  pull -- a person merges --> main[main, then production]
```

| Part | What it can do | What it never does |
| --- | --- | --- |
| `work` job | Start the agent, with an Anthropic token that lasts 10 minutes | Write to the repository |
| Agent | Edit its own copy of the repository, run code, download from npm and PyPI | Push: it has no credentials |
| `open` job | Push a branch and open a pull request, with the bot's key | Run anything the agent wrote, or merge |

## Why a person merges

The dependency factory merges its own work, because it changes only version numbers and a script
can check all of them. An agent can change anything, including the tests that would judge it.

It also reads text that strangers wrote, such as the code inside a package, and that text can try
to give it orders (prompt injection). So nothing here depends on the agent behaving well:

- It has nothing to steal. The repository is public, and its container holds no credentials.
- Anthropic checks each command and edit, and can refuse it. A call that needs a person's approval
  is refused too, because nobody is there.
- The `open` job refuses what a reviewer could miss: changes to files that steer CI, coding agents
  or Git, links, binary files, characters that a page does not show, and lockfile entries that are
  less than 3 days old or do not match npm or PyPI.
- A release can be real and still not be one we need, so the pull request lists what each package
  in a lockfile had before and has now. Nothing checks that each package gets the versions it asks
  for. The tests have to catch that.
- Its pull requests get no preview, which would run code that nobody has read. For this, Railway's
  setting "Enable Bot PR Environments" has to stay off.

## Adding a kind of work

A new kind of work is a new trigger. Anything that can run this command can use the agent, and
everything after the trigger stays the same:

```bash
gh workflow run factory_agent.yml -f title="Title of the pull request" -f task="What to do"
```

If strangers can write part of the text, as in a public issue or a logged error, have a person
approve the task first. The dependency factory avoids this by using only package names, paths and
versions.

## Cost

One task can cost up to `MAX_DOLLARS` in [agent.py](agent.py). Anthropic enforces that limit, even
if our run is cancelled, and a session can end slightly above it. The workspace's monthly limit in
the Claude Console covers all tasks together.

## Setting it up

There is no API key. GitHub signs a statement of which workflow is running, and Anthropic exchanges
it for a short-lived token. This is workload identity federation, also called keyless or OIDC
sign-in.

1. Set up [the bot](../dependency-factory/README.md#the-bot).
2. In the Claude Console, create a workspace for the factory with a monthly limit.
3. Under Workload identity, add GitHub Actions as an issuer, a service account that belongs only to
   that workspace, and a rule with the scope `workspace:developer`. The rule should accept only this
   repository, its owner's ID, the branch `main` and the event `workflow_dispatch`.
4. Save the IDs as repository variables. They are not secrets: `ANTHROPIC_ORGANIZATION_ID`,
   `ANTHROPIC_SERVICE_ACCOUNT_ID`, `ANTHROPIC_WORKSPACE_ID` and, last,
   `ANTHROPIC_FEDERATION_RULE_ID`, which turns the agent on.

## Operating it

- **Watch it:** the log of the `work` job links to the session in the Console, which shows every
  step and the cost. You can continue the session there and ask the agent about its work.
- **Turn it off:** `gh variable delete ANTHROPIC_FEDERATION_RULE_ID`. The dependency factory keeps
  running and leaves the other updates to a person.
- **Stop one task:** stop its session in the Console. Cancelling the run does not stop the agent.
- **Try a task again:** start it by hand. The dependency factory sends each title once in 30 days,
  and only when the agent's last pull request is closed.
- **When there is no pull request**, the issue "Software factory needs help" has the reason.
- **Change what it is told:** edit [instructions.md](instructions.md). That is a prompt, so run a
  task afterwards to see what the agent does with it. The next run updates Anthropic's copy.

Anthropic keeps the history of a session until you delete it in the Console.
