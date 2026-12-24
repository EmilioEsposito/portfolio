# Factory agent

[This workflow](../workflows/factory_agent.yml) takes a task from a few sentences to a change in
production. One AI agent does the work and a second one reviews it on GitHub, each with an account
of its own. When they cannot agree, or the change touches something sensitive, the owner decides.

The [dependency factory](../dependency-factory/README.md) sends it updates that need a code change,
and [another workflow](../logfire-investigate/README.md) sends it errors from production. You can
also start it with any task you like.

```mermaid
flowchart TB
  start([An upgrade, an error<br>from production, or<br>a person's task]) --> worker
  worker[<b>Worker</b><br>opens a pull request,<br>or adds to an open one] --> checks[<b>Checks and tests</b>]
  checks -- fail --> worker
  checks -- pass --> reviewer[<b>Reviewer</b><br>comments on lines]
  reviewer -- asks for changes --> worker
  reviewer -- approves --> rules{{May it merge<br>without the owner?}}
  rules -- yes --> main[main, then production]
  rules -- no --> owner[The owner decides]
```

A problem goes back to the worker twice at most, and then the owner decides. The owner also gets it
when the worker cannot fix a failed test. The tests also build both production images, which the
worker cannot do in its container. An error from production can turn out to need no change. The
worker then says why, and the run ends without a pull request.

| File | What it does |
| --- | --- |
| [run.py](run.py) | Runs the loop in GitHub Actions: starts the agents, waits for the tests, merges |
| [checks.py](checks.py) | Holds the rules for a change |
| [agent.py](agent.py) | Says what each agent is: its model, its tools, what it can reach, and its bot |
| [prompts](prompts) | Tell each agent what to do |

The agents are Claude Managed Agents. Anthropic runs the model and gives each one a container, where
it has a copy of the repository and can run code. `run.py` and `checks.py` use no AI.

## Who can do what

| | Worker | Reviewer | Program (`run.py`) |
| --- | --- | --- | --- |
| Does | Pushes a branch, opens a pull request or adds to one of its own, answers comments | Comments on lines, then approves or asks for changes | Checks the change, waits for the tests, and merges with the reviewer's bot |
| Cannot | Approve its own pull request, or change `main` | Push or merge, because it has only two tools, which write a review | Merge without an approval |

There are two bots, each a GitHub App, because GitHub does not let anybody approve their own pull
request. Keeping the two roles apart is called separation of duties, or the four-eyes principle.

It is also why the reviewer does not fix what it finds: nobody would have reviewed the fix. It
writes the fix into its comment, and the worker's session continues with that. A new reviewer then
looks at the result.

**No agent sees a token.** The keys of both bots stay in GitHub, where only workflows on `main` can
use them. The program turns them into tokens that last an hour, and makes new ones each time it
wakes the worker. Anthropic keeps those outside the containers and adds them to what leaves: one to
`git push`, one to the calls of GitHub's tools. Code in the worker's container can still push while
that token lasts, so [rules on GitHub](../dependency-factory/README.md#the-rules-for-branches) limit
it to branches of the factory.

## What waits for the owner

| What | Where to change it |
| --- | --- |
| Every file, except the ones that list versions, such as `package.json` and the lockfiles | [CODEOWNERS](../CODEOWNERS) |
| Anything but a package's version in those files, such as a script, the oldest Python that a project accepts, or a package that moves to the development list, which production does not install | [checks.py](checks.py), `settings` |
| Packages that handle sign-in, approvals or messages, that are new here, that lose something they need, or whose new version is only used outside the web app, such as in the mobile app | [checks.py](checks.py), `OWNERS_PACKAGE` and `check_lockfile` |
| What the reviewer wants a person to decide | [Its prompt](prompts/reviewer.md) |
| Everything, until the repository variable `FACTORY_AGENT_MERGES` is `true` | `gh variable set FACTORY_AGENT_MERGES --body true` |

The pull request then asks for the owner's review and says why, and the owner merges or closes it.

So an upgrade that needs only new package versions can merge by itself, and one that needs anything
else waits.

Code decides about the files, the settings and the packages, without AI. The reviewer can only add
reasons to wait. The lists start strict. When its reviews of one kind of change keep matching the
owner's opinion, take that kind off the list.

## Several pull requests at once

Pull requests can wait for the owner while the work goes on. For each new error from production, or
task that a person starts, the worker reads its open pull requests and decides:

| The new task | What the worker does |
| --- | --- |
| Is already fixed by an open pull request | Nothing, and the run ends |
| Has the same cause as one, or needs a change in the same function | Adds its change to that pull request |
| Has nothing to do with them, even if it is about the same feature | Opens a new one |

A pull request can only be merged or undone as a whole, so the worker combines only what belongs
together. After an addition, the title and the text name both tasks. GitHub cancels the earlier
approval, and the tests, the checks and a new reviewer go over all of it again. Until then it is a
draft, which nobody can merge. Then the owner decides, because it already waited for them.

An upgrade always gets a pull request of its own, and the workflows start no other while it is open:
both would change the same lockfiles.

When five are open (`MAX_PULLS` in [factory.py](../dependency-factory/factory.py)), the workflows
start nothing new. The issue "Software factory needs help" then lists each error that has to wait.
An upgrade needs no line there, because its alert stays open on GitHub.

## When an agent is wrong, or gets tricked

The agents read text that strangers wrote, such as the code inside a package, and that text can try
to give them orders (prompt injection). So nothing here relies on one agent behaving well:

- GitHub refuses a merge by the worker, a push by it to any branch but the factory's, and every
  merge by a bot without an approval.
- The program refuses what a reviewer could miss: changes to files that steer CI, coding agents or
  Git, links, binary files, characters that a page does not show, and lockfile entries that are less
  than 3 days old or do not match npm or PyPI.
- Each reviewer starts from the code on `main`, so a change cannot alter its instructions there.
- The agents read files with commands. Anthropic's `read` tool is off, because it also takes the
  `AGENTS.md` beside a file as instructions, even in a package that a stranger wrote.
- Anybody can comment on a public pull request. The program passes on only what the two bots and the
  owner wrote, and marks it as a quote.
- Anthropic checks each command and edit, and can refuse it. A call that needs a person's approval
  is refused too, because nobody is there.
- The pull request gets no preview, which would run the code before anybody has reviewed it. For
  this, Railway's setting "Enable Bot PR Environments" has to stay off.

Two risks remain. A hostile change that waits for nobody, fools the reviewer and passes the tests
reaches production. And the job that holds the keys uses a few Python packages from `uv.lock`, such
as the one that signs in as the bots. They are locked by hash, and most of them run in production
too.

## Adding a kind of work

A new kind of work is a new trigger. Anything that can run this command can use the agents, and
everything after the trigger stays the same:

```bash
gh workflow run factory_agent.yml -f title="Title of the pull request" -f task="What to do"
```

If strangers can write part of the text, as in a public issue, have a person approve the task first.
Both triggers here avoid this. The dependency factory copies only facts from an alert: its number
and severity, the package, the lockfile, the affected versions and the first fixed one. It leaves
out the text, because strangers write that. The trigger for errors uses only
[facts about the error](../logfire-investigate/README.md).

## Cost

One task can cost up to `MAX_DOLLARS` in [run.py](run.py), for the work and all reviews together.
Anthropic enforces that, even if our run is cancelled, and a session can end slightly above its
limit. The workspace's monthly limit in the Claude Console covers all tasks. The first real task, a
small upgrade, cost $0.68 before there was a review.

## Setting it up

There is no API key. GitHub signs a statement of which workflow is running, and Anthropic exchanges
it for a token that lasts 10 minutes. This is workload identity federation, also called keyless or
OIDC sign-in.

1. Set up [the bots and the rules for branches](../dependency-factory/README.md#the-bots).
2. In the Claude Console, create a workspace for the factory with a monthly limit.
3. Under Workload identity, add GitHub Actions as an issuer, a service account that belongs only to
   that workspace, and a rule with the scope `workspace:developer`. The rule should accept only the
   subject `repo:<owner>/<repository>:environment:factory`, the owner's ID, the branch `main` and
   the event `workflow_dispatch`.
4. Save the IDs as repository variables. They are not secrets: `ANTHROPIC_ORGANIZATION_ID`,
   `ANTHROPIC_SERVICE_ACCOUNT_ID`, `ANTHROPIC_WORKSPACE_ID` and, last,
   `ANTHROPIC_FEDERATION_RULE_ID`, which turns the agents on.
5. Watch a few pull requests. Then set `FACTORY_AGENT_MERGES`, so that they can merge.

## Operating it

- **Watch it:** the pull request has the discussion, and each review says what nobody checked: not
  the worker, the tests or the reviewer. The run's summary links to each session in the Console,
  which shows every step and the cost.
- **Stop one task:** close its pull request, and the run ends at its next step. To stop an agent at
  once, stop its session in the Console. Cancelling the run does not do that.
- **Undo a merge:** `gh pr revert <number>`, then merge the pull request that this opens.
- **Stop all merges:** `gh variable delete FACTORY_AGENT_MERGES`. Each change then waits for the
  owner.
- **Turn it off:** `gh variable delete ANTHROPIC_FEDERATION_RULE_ID`. The dependency factory keeps
  running and leaves the other updates to a person.
- **Try a task again:** start it by hand. The workflows send each title once in 30 days.
- **When something breaks** and there is no pull request to say so, or when an error has to wait, the
  issue "Software factory needs help" has the reason.
- **Change what the agents are told:** edit [their prompts](prompts), then run a task to see what
  they do with it. The next run updates Anthropic's copy.

Anthropic keeps the history of a session until you delete it in the Console.
