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
# first line without an indent. Trace IDs start with the time, so the highest one is the newest.
# The error that began first comes first, because one that never stops would else always be last.
SQL = r"""
WITH facts AS (
  SELECT
    trace_id, span_id, parent_span_id, end_timestamp, duration, level,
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
  max(e.trace_id) AS trace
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
}

TASK = """\
This happened in production, in one request or one scheduled job:

{errors}

`argument` is what a tool did not accept, and `problem` says why. `place` is the line that raised or
logged the error. `times` counts the last 7 days, `seconds` is the longest that it took, and `last`
is in UTC.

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


def make_tasks(rows: list[dict]) -> list[tuple[str, str]]:
    """One task for all errors in a trace, because one error often causes the next.

    The first one gives the task its name.
    """
    traces, seen = {}, set()
    for row in rows:
        error = facts(row)
        trace = error.pop("trace", None)
        around = {"tool", "route", "job"} & set(error)
        if not trace or not (around or "place" in error):
            continue  # There is nowhere to look.
        same = error.get("exception"), error.get("place")
        if "exception" in error and not around and same in seen:
            continue  # The scheduler and the web server log an exception again, on their own.
        seen.add(same)
        traces.setdefault(trace, []).append(error)
    tasks = []
    for trace, errors in traces.items():
        listed = "\n".join(
            "- " + ", ".join(f"{name} `{value}`" for name, value in error.items())
            for error in errors
        )
        tasks.append((title(errors[0]), TASK.format(errors=listed, trace=TRACE.format(trace))))
    return tasks


def main() -> None:
    tasks = make_tasks(ask_logfire())
    for name, text in tasks:
        factory.report(f"### {name}\n\n{text}")
    asked = factory.ask_agent(os.environ["GITHUB_REPOSITORY"], tasks)
    factory.report(f"**Given to the agents:** {asked or 'nothing'}")


if __name__ == "__main__":
    main()
