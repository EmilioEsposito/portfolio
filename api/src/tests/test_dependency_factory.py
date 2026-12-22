"""Offline checks for the job that lands dependency fixes on main by itself."""

import importlib.util
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / ".github/dependency-factory/factory.py"
spec = importlib.util.spec_from_file_location("dependency_factory", SCRIPT)
factory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(factory)

OLD = "2026-01-01T00:00:00Z"
WORKSPACE = """packages:
  - 'apps/*'

overrides:
  # A comment that must survive.
  "webby@<1.4.1": "1.4.1"
  "wide@>=6 <7": "^6.2.4"
  "wide@>=7 <8": "^7.5.11"

patchedDependencies:
  braces@3.0.3: patches/braces@3.0.3.patch
"""
PYPROJECT = """[project]
name = "sample"

[tool.uv]
constraint-dependencies = [
    "pylib>=1.0.0",
    "pylib-extra>=3.0.0",
]
"""


def npm_lock(web="1.4.1", mobile="2.0.0", extra="", host="") -> str:
    tarball = f", tarball: {host}/x.tgz" if host else ""
    more = f"\n  {extra}:\n    resolution: {{integrity: sha512-z==}}\n" if extra else ""
    return f"""lockfileVersion: '9.0'

importers:

  apps/my-expo-app:
    dependencies:
      parent:
        specifier: ^1.0.0
        version: 1.0.0(peer@3.0.0)

  apps/web-react-router:
    devDependencies:
      '@scope/tool':
        specifier: ^5.0.0
        version: 5.0.0

packages:

  '@scope/tool@5.0.0':
    resolution: {{integrity: sha512-a==}}

  mobile@{mobile}:
    resolution: {{integrity: sha512-b==}}

  parent@1.0.0:
    resolution: {{integrity: sha512-c==}}

  webby@{web}:
    resolution: {{integrity: sha512-d=={tarball}}}
{more}
snapshots:

  '@scope/tool@5.0.0':
    dependencies:
      webby: {web}

  mobile@{mobile}: {{}}

  parent@1.0.0(peer@3.0.0):
    dependencies:
      mobile: {mobile}

  webby@{web}: {{}}
"""


def uv_lock(release="1.0.0", uploaded=OLD) -> str:
    return f"""version = 1

[[package]]
name = "pylib"
version = "{release}"
source = {{ registry = "https://pypi.org/simple" }}
sdist = {{ url = "https://files.pythonhosted.org/p.tar.gz", upload-time = "{uploaded}" }}
"""


def files(**changed) -> dict[str, str]:
    base = {
        "uv.lock": uv_lock(),
        "apps/sernia_mcp/uv.lock": uv_lock(),
        "pnpm-lock.yaml": npm_lock(),
        "pyproject.toml": PYPROJECT,
        "apps/sernia_mcp/pyproject.toml": PYPROJECT,
        "pnpm-workspace.yaml": WORKSPACE,
    }
    return {**base, **changed}


def alert(package="webby", fix="1.4.4", spec=None, path="pnpm-lock.yaml", number=1) -> dict:
    return {
        "number": number,
        "severity": "high",
        "path": path,
        "ecosystem": "npm" if path == "pnpm-lock.yaml" else "pip",
        "package": package,
        "range": spec or f"< {fix}",
        "fix": fix,
    }


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    monkeypatch.setattr(factory, "npm_publish_time", lambda name, release: OLD)
    holds = tmp_path / "holds.json"
    holds.write_text("{}")
    monkeypatch.setattr(factory, "HOLDS", holds)


@pytest.mark.parametrize(
    ("release", "spec", "expected"),
    [
        ("7.3.7", ">= 7.0.0, < 7.3.8", True),
        ("7.3.8", ">= 7.0.0, < 7.3.8", False),
        ("6.9.9", ">= 7.0.0, < 7.3.8", False),
        ("2.10", "<= 2.10", True),
        ("2.9", "< 2.10", True),
        ("6.6", "= 6.6.0", True),
    ],
)
def test_advisory_ranges(release, spec, expected):
    assert factory.in_range(release, spec) is expected


@pytest.mark.parametrize(
    ("release", "spec"), [("1.0.0-rc.1", "< 1.0.0"), ("1.0.0", "~> 1.0"), ("1.0.0", "< 1.0.0b2")]
)
def test_an_unclear_version_or_range_goes_to_a_person(release, spec):
    with pytest.raises(factory.FactoryError):
        factory.in_range(release, spec)


def test_zero_versions_follow_each_package_manager():
    assert factory.line("npm", "0.2.2") != factory.line("npm", "0.5.1")
    assert factory.line("pip", "0.22.4") == factory.line("pip", "0.23.1")


def test_overrides_are_raised_for_one_release_line_only():
    text = factory.set_override(WORKSPACE, "webby", "1", "1.4.4")
    text = factory.set_override(text, "wide", "7", "7.5.14")
    text = factory.set_override(text, "fresh", "5", "5.51.3")
    data = yaml.safe_load(text)
    assert data["overrides"] == {
        "webby@<1.4.4": "^1.4.4",
        "wide@>=6 <7": "^6.2.4",
        "wide@>=7 <8": "^7.5.14",
        "fresh@>=5 <5.51.3": "^5.51.3",
    }
    assert "# A comment that must survive." in text
    original = yaml.safe_load(WORKSPACE)
    assert {**data, "overrides": 0} == {**original, "overrides": 0}


def test_constraints_are_raised_or_added():
    text = factory.set_constraint(PYPROJECT, "pylib", "1.2.0")
    text = factory.set_constraint(text, "other", "0.23.1")
    assert factory.tomllib.loads(text)["tool"]["uv"]["constraint-dependencies"] == [
        "pylib>=1.2.0",
        "pylib-extra>=3.0.0",
        "other>=0.23.1",
    ]


def test_lockfile_reader_agrees_with_a_yaml_parser():
    text = (ROOT / "pnpm-lock.yaml").read_text()
    data = yaml.safe_load(text)
    assert factory.npm_packages(text) == {factory._split_key(key) for key in data["packages"]}

    def node(name, value):
        return value if "@" in value.split("(")[0].lstrip("@") else f"{name}@{value}"

    importer = data["importers"][factory.TESTED_IMPORTER]
    queue = [
        node(name, entry["version"])
        for group in ("dependencies", "devDependencies", "optionalDependencies")
        for name, entry in importer.get(group, {}).items()
    ]
    seen = set()
    while queue:
        key = queue.pop()
        if key in seen:
            continue
        seen.add(key)
        for group in ("dependencies", "optionalDependencies"):
            children = (data["snapshots"][key].get(group) or {}).items()
            queue.extend(node(name, str(value)) for name, value in children)
    expected = {factory._split_key(key) for key in seen}
    assert factory.npm_reachable(text, factory.TESTED_IMPORTER) == expected


def test_plan_keeps_only_routine_fixes():
    alerts = [
        alert(fix="1.4.3", number=1),
        alert(fix="1.4.4", number=2),
        alert(fix="2.0.0", number=3),
        alert("mobile", fix="2.0.1", number=4),
        alert("pylib", fix="1.2.0", path="uv.lock", number=5),
        alert("pylib", fix="1.2.0", path="apps/sernia_mcp/uv.lock", number=6),
        alert("pylib", fix=None, spec="<= 1.0.0", path="uv.lock", number=7),
        alert(fix="1.4.0", number=8),  # main already has the fix
        alert(path="other/package-lock.json", number=9),
    ]
    plan = factory.make_plan(alerts, files())
    assert [(u["package"], [a["number"] for a in u["alerts"]]) for u in plan["routine"]] == [
        ("webby", [1, 2]),
        ("pylib", [5, 6]),
    ]
    assert plan["routine"][0]["targets"] == [
        {"path": "pnpm-lock.yaml", "line": "1", "fix": "1.4.4"}
    ]
    reasons = {a["number"]: a["reason"] for a in plan["person"]}
    assert set(reasons) == {3, 4, 7, 9}
    assert "major upgrade" in reasons[3]
    assert "mobile app" in reasons[4]
    assert "no fixed release" in reasons[7]


@pytest.mark.parametrize(("days", "routine"), [(1, 0), (-1, 1)])
def test_a_hold_ends_by_itself(days, routine):
    until = (datetime.now(UTC) + timedelta(days=days)).date().isoformat()
    factory.HOLDS.write_text(json.dumps({"webby": {"until": until, "reason": "breaks the build"}}))
    assert len(factory.make_plan([alert()], files())["routine"]) == routine


def check(after, *alerts):
    plan = factory.make_plan(list(alerts) or [alert()], files())
    return factory.problems(plan["routine"], files(), after, min_age_days=3)


def test_a_clean_update_has_no_problems():
    assert check(files(**{"pnpm-lock.yaml": npm_lock("1.4.4")})) == []


@pytest.mark.parametrize(
    ("lock", "reason"),
    [
        (npm_lock("1.4.1"), "still locks webby 1.4.1"),
        (npm_lock("1.4.4", extra="surprise@1.0.0"), "adds a new dependency, surprise"),
        (npm_lock("1.4.4", mobile="3.0.0"), "moves mobile to a new major version"),
        (npm_lock("1.4.4", host="https://evil.example"), "downloads from a new place"),
    ],
)
def test_a_suspect_npm_update_is_refused(lock, reason):
    assert reason in "; ".join(check(files(**{"pnpm-lock.yaml": lock})))


def test_a_release_must_age_before_it_lands(monkeypatch):
    now = datetime.now(UTC).isoformat()
    monkeypatch.setattr(factory, "npm_publish_time", lambda name, release: now)
    assert "less than 3 days old" in check(files(**{"pnpm-lock.yaml": npm_lock("1.4.4")}))[0]
    fresh = files(**{"uv.lock": uv_lock("1.2.0", now)})
    assert "less than 3 days old" in check(fresh, alert("pylib", "1.2.0", path="uv.lock"))[0]


def test_a_refused_package_is_rolled_back_and_the_rest_continue(monkeypatch):
    state = files()
    monkeypatch.setattr(factory, "read_files", lambda: dict(state))
    monkeypatch.setattr(factory, "write_files", state.update)

    def regenerate(unit, days):
        if unit["package"] == "webby":
            raise factory.FactoryError("cannot resolve")
        state["uv.lock"] = uv_lock("1.2.0")

    monkeypatch.setattr(factory, "regenerate", regenerate)
    plan = factory.make_plan([alert(), alert("pylib", "1.2.0", path="uv.lock")], files())
    result = factory.resolve(plan, 3)
    assert result["accepted"] == ["pylib"]
    assert result["refused"] == [{"package": "webby", "reason": "cannot resolve"}]
    assert state["pnpm-workspace.yaml"] == WORKSPACE


@pytest.fixture
def landing(monkeypatch, tmp_path):
    """A checkout with its own remote, and an update as the resolve job leaves it."""
    origin, checkout, update = (tmp_path / name for name in ("origin", "checkout", "update"))
    alerts = [alert(), alert("pylib", "1.2.0", path="uv.lock", number=2)]
    plan = factory.make_plan(alerts, files())
    after = files(**{"pnpm-lock.yaml": npm_lock("1.4.4"), "uv.lock": uv_lock("1.2.0")})
    for unit in plan["routine"]:
        after.update(factory.raise_floors(unit, after))
    for root, content in ((checkout, files()), (update, after)):
        for path, text in content.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
    (update / "result.json").write_text(json.dumps({"accepted": ["webby", "pylib"]}))

    def git(*command, cwd=checkout):
        return subprocess.run(
            ["git", *command], cwd=cwd, check=True, text=True, capture_output=True
        ).stdout.strip()

    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("add", ".")
    git("commit", "-qm", "start")
    git("remote", "add", "origin", str(origin))
    git("push", "-q", "origin", "main")

    calls = []
    real_run = factory.run

    def run(*command, cwd=checkout, env=None):
        if command[0] == "gh":
            calls.append(command)
            return ""
        return real_run(*command, cwd=cwd, env=env)

    monkeypatch.setattr(factory, "ROOT", checkout)
    monkeypatch.setattr(factory, "run", run)
    monkeypatch.setattr(factory, "read_files", lambda root=checkout: _read(root))
    monkeypatch.setattr(factory, "tests_pass", lambda *a: True)
    monkeypatch.setattr(factory, "deployed", lambda *a: "succeeded")

    class Landing:
        def __init__(self):
            self.plan, self.update, self.calls, self.git = plan, update, calls, git

        def main(self):
            return git("rev-parse", "main", cwd=origin)

        def branches(self):
            return git("branch", "--format=%(refname:short)", cwd=origin).split()

        def land(self):
            return factory.land(plan, update, "owner/repo", "42", 3)

    return Landing()


def _read(root):
    return {path: (root / path).read_text() for path in [*factory.LOCKS, *factory.MANIFESTS]}


def test_main_moves_to_the_tested_commit(landing, monkeypatch):
    tested = []
    start = landing.main()

    def tests_pass(repo, branch, sha):
        assert landing.main() == start, "main must not move before the tests pass"
        tested.append(sha)
        return True

    monkeypatch.setattr(factory, "tests_pass", tests_pass)
    assert landing.land().startswith("Landed and deployed")
    assert [landing.main()] == tested
    assert landing.branches() == ["main"]
    message = landing.git("log", "-1", "--format=%B")
    assert message.startswith("Fix 2 dependency alerts: webby, pylib")
    assert "- webby: 1.4.1 to 1.4.4 (Dependabot alerts 1)" in message
    assert any("sync-dev.yml" in call for call in landing.calls)


def test_a_failed_group_is_retried_one_package_at_a_time(landing, monkeypatch):
    start = landing.main()
    monkeypatch.setattr(factory, "tests_pass", lambda *a: False)
    assert "each package alone" in landing.land()
    assert landing.main() == start
    assert landing.branches() == ["main"]
    assert "packages=webby pylib" in landing.calls[0]
    assert "one_at_a_time=true" in landing.calls[0]


def test_a_single_failure_stops(landing, monkeypatch):
    start = landing.main()
    monkeypatch.setattr(factory, "tests_pass", lambda *a: False)
    (landing.update / "result.json").write_text(json.dumps({"accepted": ["webby"]}))
    lock = landing.update / "uv.lock"
    lock.write_text(uv_lock())
    (landing.update / "pyproject.toml").write_text(PYPROJECT)
    with pytest.raises(factory.FactoryError, match="tests failed with the webby update"):
        landing.land()
    assert landing.main() == start
    assert landing.calls == []


def test_a_newer_main_is_never_overwritten(landing, monkeypatch):
    def tests_pass(*args):
        landing.git("checkout", "-q", "-b", "other", "main~1")
        landing.git("commit", "-q", "--allow-empty", "-m", "someone else")
        landing.git("push", "-q", "origin", "other:main")
        return True

    monkeypatch.setattr(factory, "tests_pass", tests_pass)
    assert "main moved" in landing.land()
    assert landing.git("log", "-1", "--format=%s", "origin/main") == "someone else"


@pytest.mark.parametrize("path", factory.MANIFESTS)
def test_landing_refuses_a_manifest_the_resolve_job_edited(landing, path):
    start = landing.main()
    with (landing.update / path).open("a") as manifest:
        manifest.write("\n# added\n")
    with pytest.raises(factory.FactoryError, match="more than the version floors"):
        landing.land()
    assert landing.main() == start


def test_landing_repeats_the_checks(landing):
    lock = landing.update / "pnpm-lock.yaml"
    lock.write_text(npm_lock("1.4.4", host="https://evil.example"))
    with pytest.raises(factory.FactoryError, match="new place"):
        landing.land()


def test_a_failed_deploy_fails_the_run(landing, monkeypatch):
    monkeypatch.setattr(factory, "deployed", lambda *a: "failed")
    with pytest.raises(factory.FactoryError, match="production deploy failed"):
        landing.land()


@pytest.mark.parametrize(("open_issue", "command"), [("", "create"), ("7", "comment")])
def test_a_stopped_run_asks_for_help_once(monkeypatch, open_issue, command):
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        return open_issue

    monkeypatch.setattr(factory, "run", run)
    factory.ask_for_help("owner/repo", "tests failed with the webby update", "42")
    assert [call[2] for call in calls] == ["list", command]
    assert "tests failed with the webby update" in calls[1][calls[1].index("--body") + 1]


def test_workflow_keeps_write_access_away_from_package_managers():
    text = (ROOT / ".github/workflows/dependency_factory.yml").read_text()
    config = yaml.load(text, Loader=yaml.BaseLoader)
    assert set(config["on"]) == {"schedule", "workflow_dispatch"}
    assert config["permissions"] == {}
    jobs = config["jobs"]
    assert "github.ref == 'refs/heads/main'" in jobs["plan"]["if"]
    assert jobs["resolve"]["permissions"] == {"contents": "read"}
    assert "secrets." not in text
    for name, job in jobs.items():
        writes = "write" in job["permissions"].values()
        assert writes == (name == "land")
        tools = [s["uses"].split("@")[0] for s in job["steps"] if "uses" in s]
        assert ("pnpm/action-setup" in tools) == (name == "resolve")
        checkout = job["steps"][0]["with"]
        assert checkout["ref"] == "refs/heads/main"
        assert writes or checkout["persist-credentials"] == "false"
        assert all("${{" not in step.get("run", "") for step in job["steps"])


def test_other_workflows_can_be_started_by_the_factory():
    for name in ("tests.yml", "sync-dev.yml"):
        path = ROOT / ".github/workflows" / name
        config = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        assert "workflow_dispatch" in config["on"]
