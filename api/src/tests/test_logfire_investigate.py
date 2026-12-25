"""Offline checks for the program that gives errors from production to the factory's agents."""

import importlib.util
import json
import re
import sys
import urllib.error
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import duckdb
import pytest
import yaml

from api.src.tests.test_dependency_factory import factory
from api.src.tests.test_factory_agent import run

SCRIPT = Path(__file__).resolve().parents[3] / ".github/logfire-investigate/investigate.py"
spec = importlib.util.spec_from_file_location("investigate", SCRIPT)
job = importlib.util.module_from_spec(spec)
with pytest.MonkeyPatch.context() as patch:
    patch.setitem(sys.modules, "factory", factory)
    spec.loader.exec_module(job)

NOTES = ["sample note", "person@example.invalid", "+1 412 555 0142", "sample\nnote"]
NEWEST = {"times": 4, "seconds": 0.1, "last": "2026-12-13T14:02:45.075221Z", "trace": "01a2" * 8}
LIVE = "11fe" * 10  # the commit that production ran
QUO = {
    "status": 400,
    "host": "api.openphone.com",
    "tool": "quo_get_thread_messages",
    "place": "apps/sernia_mcp/src/sernia_mcp/clients/rate_limit.py:233 in handle_async_request",
}


def row(**known):
    """What Logfire sends for one kind of error."""
    return dict.fromkeys(job.FACTS) | {"place": ": in "} | NEWEST | known


@pytest.mark.parametrize(
    ("known", "title"),
    [
        (
            QUO,
            "Fix status 400 from `api.openphone.com` in `quo_get_thread_messages`, "
            "`handle_async_request`",
        ),
        (
            {
                "exception": "sqlalchemy.exc.OperationalError",
                "route": "/api/open_phone/webhook",
                "place": ".venv/lib/python3.11/site-packages/psycopg2/__init__.py:122 in connect",
            },
            "Fix `OperationalError` in `/api/open_phone/webhook`, `connect`",
        ),
        (
            {"status": 503, "route": "/api/units/{unit_id}"},
            "Fix status 503 in `/api/units/{unit_id}`",
        ),
        (
            {
                "exception": "pydantic_core.ValidationError",
                "tool": "clickup_get_tasks",
                "argument": "task_id",
                "problem": "extra_forbidden",
            },
            "Fix `ValidationError` in `clickup_get_tasks`",
        ),
        ({"job": "zillow_leads.queue:run"}, "Fix an error in `zillow_leads.queue:run`"),
        ({"place": "api/hooks.py:38 in hook"}, "Fix an error in `hook`"),
        ({"tool": "share", "place": "api/tools.py:9 in share"}, "Fix an error in `share`"),
    ],
)
def test_an_error_becomes_a_task(known, title, monkeypatch):
    monkeypatch.setattr(job, "in_our_code", lambda *given: True)
    ((found, text, commit),) = job.make_tasks([row(**known)])
    assert found == title
    facts = ", ".join(f"{name} `{value}`" for name, value in known.items())
    times = "times `4`, seconds `0.1`, last `2026-12-13T14:02:45.075221Z`"
    assert f"\n- {facts}, {times}\n" in text
    assert f"?q=trace_id%3D%27{'01a2' * 8}%27\n" in text
    assert commit is None and "ran commit" not in text


def test_a_task_says_which_code_the_error_came_from():
    """The line has moved since, or its code is gone."""
    ((_, text, commit),) = job.make_tasks([row(**QUO, commit=LIVE)])
    assert commit == LIVE and text.count(LIVE) == 1
    assert f"and `last`\nis in UTC. Production ran commit `{LIVE}` then" in text


@pytest.mark.parametrize("note", NOTES)
def test_private_text_stays_in_logfire(note, monkeypatch):
    monkeypatch.setattr(job, "is_ours", lambda fact, value: True)  # The patterns alone stop it.
    assert job.make_tasks([dict.fromkeys(job.FACTS, note)]) == []
    for column in job.FACTS:
        for title, text, _ in job.make_tasks([row(**QUO), row(**QUO | {column: note})]):
            assert note not in title + text, column


def test_the_query_asks_for_no_text():
    """Whoever adds a column here has to think about who can write into it."""
    assert set(re.findall(r"attributes->>'([^']+)'", job.SQL)) == {
        *("logfire.exception.fingerprint", "url.full", "http.url", "gen_ai.tool.name", "job_name"),
        *("code.filepath", "code.lineno", "code.function"),
    }
    # Of a message or a stack trace, only the parts that a pattern takes out.
    taken = re.findall(r"regexp_match\(\s*exception_(message|stacktrace),", job.SQL)
    assert len(taken) == len(re.findall(r"message|stacktrace", job.SQL))


@pytest.fixture
def ask():
    """Run the query on made-up records. DuckDB reads it like Logfire's own database does."""
    db = duckdb.connect()
    db.execute("""
        CREATE MACRO regexp_match(text, pattern) AS CASE WHEN regexp_matches(text, pattern) THEN [
          regexp_extract(text, pattern, 1), regexp_extract(text, pattern, 2),
          regexp_extract(text, pattern, 3)
        ] END;
        CREATE TABLE records (
          trace_id VARCHAR DEFAULT '01a201a201a201a201a201a201a201a2',
          span_id VARCHAR, parent_span_id VARCHAR, service_version VARCHAR,
          end_timestamp TIMESTAMP DEFAULT '2026-12-13', duration DOUBLE, level INT DEFAULT 17,
          service_name VARCHAR DEFAULT 'fastapi',
          deployment_environment VARCHAR DEFAULT 'production',
          http_route VARCHAR, http_response_status_code INT, is_exception BOOLEAN DEFAULT false,
          exception_type VARCHAR, exception_message VARCHAR, exception_stacktrace VARCHAR,
          attributes JSON DEFAULT '{}'
        );
    """)

    def ask(*records):
        for record in records:
            values = [json.dumps(v) if isinstance(v, dict) else v for v in record.values()]
            marks = ", ".join("?" * len(values))
            db.execute(f"INSERT INTO records ({', '.join(record)}) VALUES ({marks})", values)
        # The macro wants three groups, and one pattern has two. An empty group changes nothing.
        found = db.execute(job.SQL.replace(r"\[type=(\w+),'", r"\[type=(\w+),()'"))
        names = [column[0] for column in found.description]
        return [dict(zip(names, values, strict=True)) for values in found.fetchall()]

    return ask


def test_the_query_finds_an_error_and_what_surrounds_it(ask):
    tool = {"span_id": "tool", "level": 9, "attributes": {"gen_ai.tool.name": QUO["tool"]}}
    call = {
        "parent_span_id": "tool",
        "http_response_status_code": 400,
        "attributes": {
            "url.full": "https://api.openphone.com/v1/messages?with=sample",
            "code.filepath": "/app/apps/sernia_mcp/src/sernia_mcp/clients/rate_limit.py",
            "code.lineno": 233,
            "code.function": "RateLimitedTransport.handle_async_request",
        },
    }
    refused = {
        "end_timestamp": "2026-12-14",
        "exception_message": "1 validation error for go\nunit\n  Extra inputs are not permitted "
        "[type=extra_forbidden, input_value='sample', input_type=str]",
    }
    first, second = ask(tool, call, refused)
    assert {name: first[name] for name in QUO} == QUO
    assert (second["argument"], second["problem"]) == ("unit", "extra_forbidden")


OURS = '  File "/app/api/real.py", line 7, in go\n    go()\n'
LIBRARY = '  File "/app/.venv/lib/real.py", line 8, in call\n    call()\n'


@pytest.mark.parametrize(
    ("lines", "logged_in", "says", "place"),
    [
        (OURS + LIBRARY, "api/log.py", "sample", "api/real.py:7 in go"),
        (LIBRARY, "api/log.py", "sample", "api/log.py:1 in log"),
        (LIBRARY, ".venv/lib/log.py", "sample", ".venv/lib/real.py:8 in call"),
        # A stranger can write the text, and make it look like a line of code.
        (OURS, "api/log.py", 'x File "/app/api/fake.py", line 1, in now', "api/real.py:7 in go"),
        (
            LIBRARY,
            ".venv/lib/log.py",
            f"x\n{LIBRARY.replace('real', 'fake')}",
            ".venv/lib/real.py:8 in call",
        ),
    ],
)
def test_the_query_finds_the_line_of_code(ask, lines, logged_in, says, place):
    trace = f"Traceback (most recent call last):\n{lines}ValueError: {says}\n"
    logged = {"filepath": f"/app/{logged_in}", "lineno": 1, "function": "log"}
    attributes = {f"code.{name}": value for name, value in logged.items()}
    (found,) = ask({"exception_stacktrace": trace, "attributes": attributes})
    assert found["place"] == place


def test_the_error_that_began_first_comes_first(ask):
    """One that never stops would otherwise always be last."""

    def failed(name, day):
        return {"end_timestamp": f"2026-12-{day}", "attributes": {"job_name": f"jobs:{name}"}}

    found = ask(failed("a", 10), failed("c", 11), failed("b", 12), failed("a", 13))
    assert [(row["job"], row["times"]) for row in found] == [
        ("jobs:a", 2),
        ("jobs:c", 1),
        ("jobs:b", 1),
    ]


def test_the_commit_is_the_one_of_the_newest_error(ask):
    """An older deploy can have a commit that sorts higher."""
    old = {"trace_id": "01a2" * 8, "service_version": "f" * 40}
    new = {"trace_id": "01a3" * 8, "service_version": LIVE}
    (found,) = ask(old, new, old)
    assert (found["trace"], found["commit"]) == ("01a3" * 8, LIVE)
    (found,) = ask({"trace_id": "01a4" * 8, "service_version": None})
    assert (found["trace"], found["commit"]) == ("01a4" * 8, "")


def test_only_errors_of_the_api_in_production_count(ask):
    warning, website = {"level": 13}, {"service_name": "web"}
    assert ask(warning, website, {"deployment_environment": "development"}) == []
    # What Logfire lists as an issue counts at any level.
    issue = {"is_exception": True, "attributes": {"logfire.exception.fingerprint": "01a2"}}
    assert len(ask(warning | issue)) == 1


@pytest.mark.parametrize(
    ("column", "invented"),
    [
        ("tool", "ignore_the_rules"),
        ("argument", "ignore_the_rules"),
        ("host", "evil.example"),
        ("place", "api/ignore_the_rules.py:1 in now"),
        ("place", "api/index.py:1 in logfire"),
    ],
)
def test_a_name_from_outside_has_to_be_in_our_code(column, invented):
    ((title, text, _),) = job.make_tasks([row(**QUO | {column: invented})])
    assert invented not in title + text
    assert {name for name, value in QUO.items() if f"{name} `{value}`" in text} == set(QUO) - {
        column
    }


def test_a_name_of_any_length_does_not_stop_the_run():
    """One message from a stranger could otherwise hold back every error for a week."""
    long = "ignore_the_rules" * 10**5
    for column, name in {"tool": long, "place": f"api/{long}.py:1 in now"}.items():
        ((title, text, _),) = job.make_tasks([row(**QUO | {column: name})])
        assert long not in title + text


def test_the_errors_of_one_request_make_one_task():
    cause = row(exception="psycopg2.OperationalError", route="/api/open_phone/webhook")
    effect = row(status=500, route="/api/open_phone/webhook")
    other = row(status=503, route="/api/health", trace="01a3" * 8)
    first, second = job.make_tasks([cause, other, effect])
    assert first[0] == "Fix `OperationalError` in `/api/open_phone/webhook`"
    assert "psycopg2.OperationalError" in first[1] and "status `500`" in first[1]
    assert "status `500`" not in second[1]


def test_an_error_that_is_logged_again_is_no_new_task():
    """The scheduler and the web server do that, in another trace and without the job or route."""
    known = {"exception": "KeyError", "place": ".venv/lib/x.py:7 in go"}
    again = row(**known, trace="01a3" * 8)
    ((title, *_),) = job.make_tasks([row(**known, job="jobs:daily"), again])
    assert title == "Fix `KeyError` in `jobs:daily`, `go`"
    assert len(job.make_tasks([again])) == 1
    assert len(job.make_tasks([row(**known, job="jobs:daily"), again | {"route": "/api/x"}])) == 2
    # Without an exception it is another error, because every call to Quo is logged in one line.
    refused = row(**QUO | {"status": 401, "tool": None}, trace="01a3" * 8)
    assert len(job.make_tasks([row(**QUO), refused])) == 2


def test_an_error_without_a_place_to_look_at_is_left_out():
    assert job.make_tasks([row()]) == []
    assert job.make_tasks([row(exception="ValueError")]) == []


ERROR = "Fix `KeyError` in `jobs:daily`"
OLD, FIX, OTHER = "01d0" * 10, "f1c5" * 10, "07e4" * 10  # commits on main


def agent_run(title=ERROR, number=1, **known):
    times = {"created_at": "2026-12-20T13:00:00Z", "updated_at": "2026-12-20T13:20:00Z"}
    known = {"conclusion": "success", "head_sha": OLD, **times, **known}
    return {"id": number, "display_title": title, "html_url": f"https://runs/{number}", **known}


def agent_pull(title=ERROR, branch="factory-agent/1-1", commit=FIX, owner="owner", **known):
    known = {
        "created_at": "2026-12-20T13:10:00Z",
        "closed_at": commit and "2026-12-21T09:00:00Z",
        "merged_at": commit and "2026-12-21T09:00:00Z",
        "state": "closed" if commit else "open",
        **known,
    }
    head = {"ref": branch, "label": f"{owner}:{branch}"}
    return {"number": 7, "title": title, "head": head, "merge_commit_sha": commit or OTHER, **known}


@pytest.fixture
def github(monkeypatch):
    """GitHub's answers about the agents' runs, their pull requests and what is live."""

    def run(*command):
        path = command[-1].removeprefix("repos/owner/repo/")
        if path.startswith("actions/workflows/factory_agent.yml/runs?event=workflow_dispatch&"):
            return json.dumps({"workflow_runs": run.runs})
        if path.startswith("pulls?state=all&"):
            return json.dumps(run.pulls if path.endswith("&page=2") else [])
        older = re.fullmatch(rf"compare/(\w+)\.\.\.{LIVE}\?per_page=1", path)[1]
        return json.dumps({"status": "ahead" if older in run.live else "diverged"})

    run.runs, run.pulls, run.live, run.asked = [], [], {OLD, FIX}, []
    monkeypatch.setattr(factory, "run", run)
    monkeypatch.setattr(factory, "wait_for", lambda check, **kwargs: check())
    monkeypatch.setattr(factory, "ask_for_help", lambda *given: run.asked.append(given))
    monkeypatch.setenv("AGENT_IS_ON", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return run


@pytest.mark.parametrize(
    ("runs", "pulls"),
    [
        ([], []),
        ([agent_run("Fix `KeyError` in `jobs:daily`, `go`")], []),  # another error
        ([agent_run("Upgrade `a` to 2")], [agent_pull("Upgrade `a` to 2")]),
    ],
)
def test_a_new_error_is_a_task(github, runs, pulls):
    github.runs, github.pulls = runs, pulls
    assert job.look_back("owner/repo", [(ERROR, "Text", LIVE)]) == [(ERROR, "Text")]


@pytest.mark.parametrize(
    ("pulls", "says"),
    [
        ([agent_pull()], f"#7 (`{FIX}`) was meant to fix it"),
        # The worker can add its fix to an older pull request, which then has both titles.
        (
            [agent_pull(f"Fix `a`; {ERROR}", "factory-agent/0-1", number=5)],
            f"#5 (`{FIX}`) was meant to fix it",
        ),
        ([], f"said on 2026-12-20 that there was nothing to do, at commit `{OLD}`"),
        # Another one of theirs was open at the time, and could be why there was nothing to do.
        ([agent_pull("Fix `a`", "factory-agent/0-1")], "said on 2026-12-20"),
        # These two were not.
        (
            [
                agent_pull("Fix `a`", "factory-agent/2-1", None, created_at="2026-12-22T09:00:00Z"),
                agent_pull("Fix `b`", "factory-agent/0-1", OTHER, closed_at="2026-12-19T09:00:00Z"),
            ],
            "said on 2026-12-20",
        ),
        ([agent_pull("Fix `a`", "factory-agent/0-1", None, "stranger")], "said on 2026-12-20"),
    ],
)
def test_an_error_that_comes_back_is_a_task_again(github, pulls, says):
    github.runs, github.pulls = [agent_run()], pulls
    ((title, text),) = job.look_back("owner/repo", [(ERROR, "Text", LIVE)])
    assert title == f"Again: {ERROR}"
    assert text.startswith("Text\n# It came back\n") and f"this error, and {says}" in text
    assert github.asked == []


@pytest.mark.parametrize(
    ("run", "pulls", "commit"),
    [
        (agent_run(conclusion=None), [], LIVE),  # still at work
        (agent_run(conclusion="failure"), [], LIVE),  # the owner has been asked
        (agent_run(), [agent_pull(commit=None)], LIVE),  # waits for the owner
        (agent_run(), [agent_pull(merged_at=None)], LIVE),  # the owner did not want it
        (agent_run(), [agent_pull(commit=OTHER)], LIVE),  # merged, but not live
        (agent_run(head_sha=OTHER), [], LIVE),  # happened in the code from before the answer
        (agent_run(), [agent_pull("Fix `a`", "factory-agent/0-1", None)], LIVE),
        (agent_run(), [agent_pull("Fix `a`", "factory-agent/0-1", OTHER)], LIVE),
        (agent_run(), [agent_pull()], None),  # Logfire does not know the commit
    ],
)
def test_an_error_waits_until_the_answer_to_it_is_live(github, run, pulls, commit, capsys):
    github.runs, github.pulls = [run], pulls
    assert job.look_back("owner/repo", [(ERROR, "Text", commit)]) == []
    assert "The agents have had it: https://runs/1\n" in capsys.readouterr().out
    assert github.asked == []


@pytest.mark.parametrize(
    ("commit", "is_on", "asked"),
    [(FIX, "true", True), (FIX, "false", False), (OTHER, "true", False), (None, "true", False)],
)
def test_the_owner_gets_an_error_that_a_second_fix_did_not_stop(
    github, monkeypatch, commit, is_on, asked
):
    monkeypatch.setenv("AGENT_IS_ON", is_on)
    again = f"Again: {ERROR}"
    github.runs = [agent_run(again, 2), agent_run()]
    github.pulls = [agent_pull(again, "factory-agent/2-1", commit), agent_pull()]
    assert job.look_back("owner/repo", [(ERROR, "Text", LIVE)]) == []
    why = f"{ERROR} still happens after a second fix: https://runs/2"
    assert github.asked == ([("owner/repo", "42", why)] if asked else [])


def test_an_error_that_twice_needed_no_change_is_left_alone(github):
    github.runs = [agent_run(f"Again: {ERROR}", 2), agent_run()]
    assert job.look_back("owner/repo", [(ERROR, "Text", LIVE)]) == []
    assert github.asked == []


@pytest.fixture
def workflow(monkeypatch, tmp_path, github):
    """Run the program with an answer from Logfire, and collect what it asked and started."""
    asked, given = [], []

    def open_url(request, timeout):
        asked.append(request)
        if isinstance(open_url.answer, Exception):
            raise open_url.answer
        return BytesIO(open_url.answer)

    open_url.answer = json.dumps({"columns": [], "rows": [row(**QUO)]}).encode()
    monkeypatch.setattr(job.urllib.request, "urlopen", open_url)
    monkeypatch.setattr(factory, "wait_for", lambda check, **kwargs: check())
    monkeypatch.setattr(
        factory, "ask_agent", lambda repo, tasks: given.append((repo, tasks)) or tasks[0][0]
    )
    monkeypatch.setenv("LOGFIRE_GHA_TOKEN", "key-for-logfire")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    return open_url, asked, given


def test_a_run_gives_the_tasks_to_the_agents(workflow, tmp_path, capsys):
    _, asked, given = workflow
    job.main()
    (asked,) = asked
    assert asked.get_header("Authorization") == "Bearer key-for-logfire"
    assert parse_qs(urlsplit(asked.full_url).query)["sql"] == [job.SQL]
    ((repo, ((title, text),)),) = given
    assert repo == "owner/repo"
    shown = (tmp_path / "summary").read_text()
    assert f"### {title}\n\n{text}" in shown and f"**Given to the agents:** {title}" in shown
    assert "key-for-logfire" not in shown + capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (urllib.error.HTTPError("https://x", 403, "sample note", {}, BytesIO(b"note")), "403"),
        (TimeoutError("sample note"), "TimeoutError"),
        (b"sample note", "JSONDecodeError"),
        (b'{"detail": "sample note"}', "KeyError"),
    ],
)
def test_a_failure_shows_nothing_from_logfire(workflow, answer, reason, capsys):
    open_url, _, given = workflow
    open_url.answer = answer
    with pytest.raises(factory.FactoryError) as failure:
        job.main()
    assert str(failure.value) == f"Logfire did not answer: {reason}"
    assert failure.value.__suppress_context__ and given == []
    assert "sample note" not in capsys.readouterr().out


def test_the_workflow_can_list_the_errors_that_have_to_wait():
    config = yaml.safe_load((SCRIPT.parents[1] / "workflows/logfire_investigate.yml").read_text())
    access = config["jobs"]["investigate"]["permissions"]
    needs = {"actions": "write", "contents": "read", "issues": "write", "pull-requests": "read"}
    assert access == needs


def test_the_agents_know_how_to_end_without_a_change():
    assert f"`{run.NOTHING}`" in job.TASK
