#!/usr/bin/env python3
"""Give a new error from production to the factory's agents. README.md beside this file says more.

The text of an error can hold somebody's private data, or words that a stranger wrote to steer an
AI. The agents can push to this repository, and it is public. So this program asks Logfire only for
facts, such as the type of an error and the line of code where it happened.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.with_name("dependency-factory")))
import factory  # the GitHub helpers that every lane uses

LOGFIRE = "https://logfire-us.pydantic.dev"
TRACE = LOGFIRE + "/espo412/portfolio?q=trace_id%3D%27{}%27"
DAYS = 7  # how long an error can wait for its turn, because each run gives the agents only one

# One row for each kind of error, with what surrounds it: a tool, a route or a scheduled job.
# `refused` is the argument that a tool did not accept and the kind of problem, without the value.
# `place` is the last line of our own code in the stack trace, else the line that logged the error,
# else a line of a library. The text of an error can hold a line that looks like one of these. So
# `is_ours` checks our own lines, and the pattern for a library stops where the text begins, at the
# first line without an indent. Trace IDs start with the time, so the highest one is the newest, and
# `commit` is what production ran then: it stands behind the 32 characters of that ID.
# The error that began first comes first, because one that never stops would else always be last.
SQL = r"""
WITH facts AS (
  SELECT
    trace_id, span_id, parent_span_id, end_timestamp, duration, level, service_version,
    service_name, deployment_environment, exception_type, http_route,
    http_response_status_code AS status,
    is_exception AND (attributes->>'logfire.exception.fingerprint') IS NOT NULL AS issue,
    split_part(
      split_part(coalesce(attributes->>'url.full', attributes->>'http.url'), '//', 2), '/', 1
    ) AS host,
    attributes->>'gen_ai.tool.name' AS tool,
    attributes->>'job_name' AS job,
    regexp_match(
      exception_message, '^\d+ validation errors? for \S+\s+(\w+)\s[^\[]*\[type=(\w+),'
    ) AS refused,
    coalesce(
      regexp_match(
        exception_stacktrace,
        '(?s).*\n[ |]+File "/app/((?:api|apps)/[^"]+)", line (\d+), in (\w+)'
      ),
      regexp_match(
        concat_ws(
          ' ',
          attributes->>'code.filepath', attributes->>'code.lineno', attributes->>'code.function'
        ),
        '^(?:/app/)?((?:api|apps)/\S+) (\d+) (?:\S*\.)?(\w+)$'
      ),
      regexp_match(
        exception_stacktrace,
        '^Traceback [^\n]*\n(?:  [^\n]*\n)*  File "/app/(\.venv/[^"]+)", line (\d+), in (\w+)'
      )
    ) AS place
  FROM records
)
SELECT
  e.exception_type AS exception,
  e.status,
  CASE WHEN e.http_route IS NULL THEN e.host END AS host,
  coalesce(e.tool, p.tool) AS tool,
  e.refused[1] AS argument,
  e.refused[2] AS problem,
  coalesce(e.http_route, p.http_route) AS route,
  coalesce(e.job, p.job) AS job,
  concat(e.place[1], ':', e.place[2], ' in ', e.place[3]) AS place,
  count(*) AS times,
  round(max(e.duration)::numeric, 1) AS seconds,
  max(e.end_timestamp) AS last,
  max(e.trace_id) AS trace,
  substr(max(concat(e.trace_id, e.service_version)), 33) AS commit
FROM facts e LEFT JOIN facts p ON p.trace_id = e.trace_id AND p.span_id = e.parent_span_id
WHERE e.service_name = 'fastapi' AND e.deployment_environment = 'production'
  AND (e.level >= 17 OR e.issue)
GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9
ORDER BY min(e.end_timestamp)
"""

# What each fact looks like. Anything else, or anything longer, stays out of the task.
MAX_LENGTH = 200
FACTS = {
    "exception": r"[\w.]+",
    "status": r"\d{3}",
    "host": r"[\w.-]+",
    "tool": r"\w+",
    "argument": r"\w+",
    "problem": r"extra_forbidden|unexpected_keyword_argument|missing|[a-z]{1,9}_(type|parsing|error)",
    "route": r"/api/[\w/{}-]+",
    "job": r"[\w.]+:[\w.]+",
    "place": r"((api|apps)/[\w/-]+|\.venv/[\w./-]+)\.py:\d+ in \w+",
    "times": r"\d+",
    "seconds": r"\d+(\.\d+)?",
    "last": r"[\dT:.Z+-]+",
    "trace": r"[0-9a-f]{32}",
    "commit": r"[0-9a-f]{40}",
}

TASK = """\
This happened in production, in one request or one scheduled job:

{errors}

`argument` is what a tool did not accept, and `problem` says why. `place` is the line that raised or
logged the error. `times` counts the last 7 days, `seconds` is the longest that it took, and `last`
is in UTC.{ran}

You cannot see more than this. The messages and the data stay in Logfire, because they can hold
private data, or words that a stranger wrote to steer you. The owner can open them:
{trace}

Find the cause in the code.

- If it is a bug, fix the cause, and add a test that fails without your fix. Do not just hide the
  error.
- If nobody has to act on an error like this, such as a bad request from a stranger, log it at a
  lower level.
- If the code already deals with it, or a later commit or an open pull request fixes it, there is
  nothing to do. Look in `git log`, after `git fetch --unshallow origin` if it is short. Then push
  nothing, and start your last message with `Nothing to do:` and the reason.
- If the facts fit several causes, do not guess. Stop, and say which causes, and what the owner
  should look for in the trace.
"""

RAN = " Production ran commit `{commit}` then, so look up the line in that version."

# The start of the title when an error comes back. It makes this another task, which the agents can
# also get once in 30 days.
AGAIN = "Again: "

CAME_BACK = """
# It came back

An agent already had this error, and {answer}. Production has had that code since, and the error
happened again.

- If there was a fix, find out why it was not enough before you change anything. `git show` has it.
- If the answer was that there is nothing to do, check it again. If an earlier change was taken for
  the fix, it did not work. If the code deals with this error and nobody has to act, there is still
  nothing to do.
"""


def ask_logfire() -> list[dict]:
    since = datetime.now(UTC) - timedelta(days=DAYS)
    query = {"sql": SQL, "min_timestamp": since.isoformat(), "json_rows": "true"}
    token = {"Authorization": f"Bearer {os.environ['LOGFIRE_GHA_TOKEN']}"}
    url = f"{LOGFIRE}/v1/query?{urllib.parse.urlencode(query)}"
    request = urllib.request.Request(url, headers=token)

    def rows():
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                return json.load(answer)["rows"]
        except (OSError, ValueError, KeyError) as error:
            # The answer itself stays out of the log, which is public.
            what = getattr(error, "code", type(error).__name__)
            raise factory.FactoryError(f"Logfire did not answer: {what}") from None

    return factory.wait_for(rows, minutes=3)


def in_our_code(words: str, files: str = "*.py") -> bool:
    """Tests do not count, because they hold made-up names."""
    search = ["git", "grep", "-qwF", "-e", words, "--", files, ":!*/tests/*"]
    return subprocess.run(search, cwd=factory.ROOT).returncode == 0


def function_of(place: str) -> str:
    return place.rsplit(" in ", 1)[-1]


def is_ours(fact: str, value: str) -> bool:
    """Names that can come from outside have to be in our code, else a sentence could hide in one.

    An AI model can invent a tool or an argument, for example because a message told it to. A
    browser picks the host that takes its notifications. A line of code can come from the text of
    an error, so its file has to define its function.
    """
    if fact == "place" and not value.startswith(".venv/"):
        return in_our_code(f"def {function_of(value)}", value.split(":")[0])
    return fact not in ("tool", "argument", "host") or in_our_code(value)


def facts(row: dict) -> dict[str, str]:
    """What is safe to pass on from a row."""
    found = {name: str(row[name] or "") for name in FACTS}
    short = {name: value for name, value in found.items() if len(value) <= MAX_LENGTH}
    return {n: v for n, v in short.items() if re.fullmatch(FACTS[n], v) and is_ours(n, v)}


def title(error: dict[str, str]) -> str:
    what = "an error"
    if "exception" in error:
        what = f"`{error['exception'].rsplit('.', 1)[-1]}`"
    elif "status" in error:
        what = f"status {error['status']}"
        what += f" from `{error['host']}`" if "host" in error else ""
    where = [error[name] for name in ("tool", "route", "job") if name in error][:1]
    if "place" in error:
        where.append(function_of(error["place"]))
    return f"Fix {what} in " + ", ".join(f"`{name}`" for name in dict.fromkeys(where))


def make_tasks(rows: list[dict]) -> list[tuple[str, str, str | None]]:
    """One task for all errors in a trace, because one error often causes the next.

    The first one gives the task its name. The last part is the commit that production ran.
    """
    traces, commits, seen = {}, {}, set()
    for row in rows:
        error = facts(row)
        trace, commit = error.pop("trace", None), error.pop("commit", None)
        around = {"tool", "route", "job"} & set(error)
        if not trace or not (around or "place" in error):
            continue  # There is nowhere to look.
        same = error.get("exception"), error.get("place")
        if "exception" in error and not around and same in seen:
            continue  # The scheduler and the web server log an exception again, on their own.
        seen.add(same)
        traces.setdefault(trace, []).append(error)
        commits[trace] = commit
    tasks = []
    for trace, errors in traces.items():
        listed = "\n".join(
            "- " + ", ".join(f"{name} `{value}`" for name, value in error.items())
            for error in errors
        )
        ran = RAN.format(commit=commits[trace]) if commits[trace] else ""
        text = TASK.format(errors=listed, ran=ran, trace=TRACE.format(trace))
        tasks.append((title(errors[0]), text, commits[trace]))
    return tasks


class Earlier:
    """What the agents did about the errors of the last 30 days, and if it helped.

    Nobody has to watch a deploy for this. An error can take days to happen again, and then the
    commit that it ran on says if the fix was live.
    """

    def __init__(self, repo: str):
        self.repo = repo
        since = (datetime.now(UTC) - timedelta(days=30)).date()
        asked = f"event=workflow_dispatch&created=%3E%3D{since}&per_page=100"
        path = f"actions/workflows/{factory.AGENT}/runs?{asked}"
        self.runs = self.read(path)["workflow_runs"]  # the newest first
        path = "pulls?state=all&sort=created&direction=desc&per_page=100&page="
        pulls = [pull for page in (1, 2, 3) for pull in self.read(f"{path}{page}")]
        # A stranger can give a branch in a fork any name, but not the owner of that fork.
        ours = f"{repo.split('/')[0]}:factory-agent/"
        self.pulls = [pull for pull in pulls if pull["head"]["label"].startswith(ours)]

    def read(self, path: str):
        """Read from GitHub's API, and survive a moment without it."""
        command = ("gh", "api", f"repos/{self.repo}/{path}")
        return factory.wait_for(lambda: json.loads(factory.run(*command)), minutes=2)

    def last_run(self, name: str) -> dict | None:
        names = (name, AGAIN + name)
        return next((run for run in self.runs if run["display_title"] in names), None)

    def pulls_of(self, run: dict) -> list[dict]:
        """The pull request of a run, which can be an older one that it added its change to."""
        branch, name = f"factory-agent/{run['id']}-", run["display_title"]
        return [
            pull
            for pull in self.pulls
            if pull["head"]["ref"].startswith(branch) or name in pull["title"].split("; ")
        ]

    def answer(self, run: dict) -> tuple[str, list[str]] | None:
        """What came out of a run, and the commits that production needs before it can help.

        None if there is nothing to wait for: it is not done, it failed, or its fix is not merged.
        """
        if run["conclusion"] != "success":
            return None
        if pulls := self.pulls_of(run):
            if not all(pull["merged_at"] for pull in pulls):
                return None
            merged = [pull["merge_commit_sha"] for pull in pulls]
            listed = " and ".join(
                f"#{pull['number']} (`{pull['merge_commit_sha']}`)" for pull in pulls
            )
            return f"{listed} was meant to fix it", merged
        # The agent said that there is nothing to do. One reason can be a pull request that was open
        # then and fixes this too, so all of those have to be live as well.
        start, end = run["created_at"], run["updated_at"]
        open_then = [
            pull
            for pull in self.pulls
            if pull["created_at"] <= end and (pull["closed_at"] or end) >= start
        ]
        if any(pull["state"] == "open" for pull in open_then):
            return None
        merged = [pull["merge_commit_sha"] for pull in open_then if pull["merged_at"]]
        said = f"said on {end[:10]} that there was nothing to do, at commit `{run['head_sha']}`"
        return said, [run["head_sha"], *merged]

    def has(self, commit: str, older: str) -> bool:
        compared = self.read(f"compare/{older}...{commit}?per_page=1")
        return compared["status"] in ("ahead", "identical")


def look_back(repo: str, tasks: list[tuple[str, str, str | None]]) -> list[tuple[str, str]]:
    """Take out the errors that the agents have had, but give back one that their answer did not stop.

    After a second fix, the owner gets it.
    """
    earlier, left = Earlier(repo), []
    for name, text, commit in tasks:
        if not (run := earlier.last_run(name)):
            left.append((name, text))
            continue
        answer = commit and earlier.answer(run)
        came_back = answer and all(earlier.has(commit, older) for older in answer[1])
        if came_back and run["display_title"] == name:
            left.append((AGAIN + name, text + CAME_BACK.format(answer=answer[0])))
            continue
        factory.report(f"### {name}\n\nThe agents have had it: {run['html_url']}")
        if came_back and earlier.pulls_of(run) and os.environ.get("AGENT_IS_ON") == "true":
            why = f"{name} still happens after a second fix: {run['html_url']}"
            factory.ask_for_help(repo, os.environ["GITHUB_RUN_ID"], why)
    return left


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    tasks = look_back(repo, make_tasks(ask_logfire()))
    for name, text in tasks:
        factory.report(f"### {name}\n\n{text}")
    asked = factory.ask_agent(repo, tasks)
    factory.report(f"**Given to the agents:** {asked or 'nothing'}")


if __name__ == "__main__":
    main()
