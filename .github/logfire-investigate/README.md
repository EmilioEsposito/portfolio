# Errors from production

Twice a day, [this workflow](../workflows/logfire_investigate.yml) looks for errors in Logfire and
gives one of them to the [factory agent](../factory-agent/README.md). The agent looks for the cause
and opens a pull request with a fix, or says that there is nothing to do. A change to code waits for
the owner.

Logfire's own [alerts](../../logfire/alerts/README.md) still report errors in Slack.

## What the agent gets to see

It gets facts about an error, and never its text:

| Fact | Example |
| --- | --- |
| What went wrong | `sqlalchemy.exc.OperationalError`, status `400` from `api.openphone.com`, or an argument that a tool refused, without its value |
| Where | The line of code, and the route, the scheduled job or the AI tool |
| When and how often | The last time, the number of times, and the longest that it took |
| In which code | The commit that production ran the last time |

The text of an error can hold private data, such as a tenant's message. It can also hold words that a
stranger wrote to steer an AI (prompt injection). The agent can push to this repository, which is
public, so either could do harm. For that reason [investigate.py](investigate.py) asks Logfire only
for the facts, and it leaves out one that does not look as it should.

Some names can come from outside, so they count only if our code contains them:

| Name | How a stranger could choose it |
| --- | --- |
| A tool, or an argument | An AI model can invent one, for example because a message told it to |
| The host that answered | A browser picks the one that takes its notifications |
| A line of our code | The text of an error can hold a line that looks like one |

Logfire would also copy a caller's `baggage` header onto our records, so
[logfire_config.py](../../api/src/utils/logfire_config.py) does not read that header.

Some errors cannot be explained from facts alone. The agent then does not guess. It says what to
look for in Logfire, and the issue "Software factory needs help" passes that on to the owner. The run
that it links to has the link to the error.

## Which error comes next

- All errors of one request or one scheduled job are one task, because one often causes the next.
  The scheduler and the web server log an exception a second time, and that is no new task.
- The error that began first comes first. Each run gives the agent one, so the others wait for the
  next run, up to 7 days.
- While five pull requests of the agent are open, a run starts nothing. It lists the errors that wait
  in the issue "Software factory needs help".
- Each task is given once in 30 days, unless the error comes back.
- Only production counts. An error without a route, a job, a tool or a line of code is left out,
  because there is nothing to look at.

## When an error comes back

A fix can miss the cause, and "nothing to do" can be wrong. So an error that happens again gets one
more try, as a task whose title starts with `Again:`. It counts only if production already ran the
code that should have stopped it:

| What the agent did | What production has to run |
| --- | --- |
| Opened a pull request | That pull request, merged |
| Said that there is nothing to do | The code that it looked at, and what was merged of the agents' pull requests that were open then, because one of those can be the reason |

If a second merged fix does not stop the error either, the issue "Software factory needs help" gives
it to the owner.

Nothing watches production right after a deploy. The alert in Slack already looks every 5 minutes,
and errors here are too rare to show up again that soon. The commit of the error says if the fix was
live, however long that takes. The API sends it to Logfire as `service_version`, which
[logfire_config.py](../../api/src/utils/logfire_config.py) sets. Without it, no error counts as back.

## Operating it

- **See what it would do:** `gh workflow run logfire_investigate.yml -f dry_run=true`. The run's
  summary lists the tasks and the errors that the agents have had, and the agent gets none.
- **Turn it off:** `gh workflow disable logfire_investigate.yml`.
- **Its key:** `LOGFIRE_GHA_TOKEN`, a Logfire read token, in the GitHub environment
  `logfire-routine`, which only `main` can use. The key can read all text in Logfire, so the agents
  never get it.
