#!/usr/bin/env python3
"""Fix routine Dependabot alerts and land them on main without a person.

The workflow runs three commands, each in a job with only the access it needs:

  plan     reads the open alerts and sorts them into a routine lane and a list for a person
  resolve  raises version floors and regenerates the lockfiles, one package at a time
  land     checks the result again, runs the Tests workflow on it, and moves main to it

Only the standard library is used, so nothing the factory updates runs inside `plan` or
`land`. README.md beside this file has the rules and the reasons for them.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOLDS = Path(__file__).resolve().with_name("holds.json")
UV_PROJECTS = {
    "uv.lock": "pyproject.toml",
    "apps/sernia_mcp/uv.lock": "apps/sernia_mcp/pyproject.toml",
}
NPM_LOCK = "pnpm-lock.yaml"
NPM_MANIFEST = "pnpm-workspace.yaml"
NPM_DEPENDENCIES = ("dependencies", "optionalDependencies")
LOCKS = [*UV_PROJECTS, NPM_LOCK]
MANIFESTS = [*UV_PROJECTS.values(), NPM_MANIFEST]
# CI builds and tests this app. Nothing in CI builds the mobile app.
TESTED_IMPORTER = "apps/web-react-router"
MIN_AGE_DAYS = 3
DEPLOYS = ("portfolio - fastapi", "portfolio - react-router")


class FactoryError(Exception):
    """A package or run that must not land, with the reason to show."""


# --- Versions ----------------------------------------------------------------


def version(text: str) -> tuple[int, ...]:
    """Parse a plain numeric version. Anything else needs a person."""
    if not re.fullmatch(r"\d+(\.\d+)*", text):
        raise FactoryError(f"version {text} is not a plain number")
    parts = [int(part) for part in text.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def in_range(text: str, spec: str) -> bool:
    """Match GitHub's advisory ranges, for example `>= 7.0.0, < 7.3.8`."""
    found = version(text)
    for clause in spec.split(","):
        match = re.fullmatch(r"\s*(>=|<=|>|<|=)\s*(\S+)\s*", clause)
        if not match:
            raise FactoryError(f"range {spec!r} is not understood")
        limit = version(match[2])
        if not {
            ">=": found >= limit,
            "<=": found <= limit,
            ">": found > limit,
            "<": found < limit,
            "=": found == limit,
        }[match[1]]:
            return False
    return True


def line(ecosystem: str, text: str) -> str:
    """The release line a version belongs to; moving to another line is a major upgrade.

    npm overrides replace the range a consumer asked for, so they follow caret rules, where
    0.2 to 0.5 is breaking. uv never leaves the range a consumer declared, so for Python the
    first number is enough.
    """
    numbers = [int(part) for part in re.findall(r"\d+", text)[:2]] + [0, 0]
    if ecosystem == "npm" and numbers[0] == 0:
        return f"0.{numbers[1]}"
    return str(numbers[0])


# --- Lockfiles ---------------------------------------------------------------


def uv_packages(text: str) -> dict[tuple[str, str], str]:
    """Map each locked (name, version) to its earliest upload time."""
    found = {}
    for package in tomllib.loads(text)["package"]:
        if "registry" not in package["source"]:
            continue
        files = [*package.get("wheels", []), *filter(None, [package.get("sdist")])]
        # tomllib leaves uv's quoted timestamps as strings; ISO strings sort by time.
        times = [str(file["upload-time"]) for file in files if "upload-time" in file]
        found[package["name"], package["version"]] = min(times, default="")
    return found


def _split_key(key: str) -> tuple[str, str]:
    """`@scope/name@1.2.3(peer@4)` becomes (`@scope/name`, `1.2.3`)."""
    name, _, rest = key.split("(")[0].rpartition("@")
    return name, rest


def npm_packages(text: str) -> set[tuple[str, str]]:
    section = text.split("\npackages:\n", 1)[1].split("\nsnapshots:\n", 1)[0]
    return {_split_key(key) for key in re.findall(r"^  '?([^\s'].*?)'?:$", section, re.M)}


def npm_reachable(text: str, importer: str) -> set[tuple[str, str]]:
    """Every (name, version) installed for one workspace package."""
    graph: dict[str, list[str]] = defaultdict(list)
    roots: list[str] = []
    section = owner = group = name = ""
    for raw in text.splitlines():
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip())
        key, _, value = raw.strip().partition(": ")
        key, value = key.removesuffix(":").strip("'"), value.strip("'")
        if indent == 0:
            section, owner, group = key, "", ""
        elif indent == 2:
            owner, group = key, ""
        elif indent == 4:
            group = key
        elif section == "importers" and owner == importer:
            if indent == 6:
                name = key
            elif indent == 8 and key == "version":
                roots.append(value if "@" in value.split("(")[0] else f"{name}@{value}")
        elif section == "snapshots" and indent == 6 and group in NPM_DEPENDENCIES:
            aliased = "@" in value.split("(")[0].lstrip("@")
            graph[owner].append(value if aliased else f"{key}@{value}")
    if not roots:
        raise FactoryError(f"{importer} is not in {NPM_LOCK}")
    seen: set[str] = set()
    while roots:
        node = roots.pop()
        if node not in seen:
            seen.add(node)
            roots.extend(graph[node])
    return {_split_key(node) for node in seen}


def locked(path: str, text: str) -> set[tuple[str, str]]:
    return npm_packages(text) if path == NPM_LOCK else set(uv_packages(text))


def vulnerable(alert: dict, files: dict[str, str]) -> list[str]:
    name = alert["package"]
    if alert["ecosystem"] == "pip":
        name = re.sub(r"[-_.]+", "-", name).lower()
    versions = {v for n, v in locked(alert["path"], files[alert["path"]]) if n == name}
    return sorted(v for v in versions if in_range(v, alert["range"]))


# --- Version floors ----------------------------------------------------------


def set_constraint(text: str, name: str, fix: str) -> str:
    """Raise or add `name>=fix` in [tool.uv] constraint-dependencies."""
    match = re.search(r"^constraint-dependencies = \[\n(.*?)^\]$", text, re.M | re.S)
    if not match:
        raise FactoryError("constraint-dependencies was not found")
    entry = f'    "{name}>={fix}",\n'
    body, count = re.subn(rf'^    "{re.escape(name)}>=[^"]*",\n', entry, match[1], flags=re.M)
    if not count:
        body = match[1] + entry
    return text[: match.start(1)] + body + text[match.end(1) :]


def set_override(text: str, name: str, release_line: str, fix: str) -> str:
    """Raise or add the pnpm override for one release line of a package."""
    head, marker, rest = text.partition("\noverrides:\n")
    if not marker:
        raise FactoryError("overrides was not found")
    # The section ends at the next line that starts in the first column.
    end = re.search(r"^\S", rest, re.M)
    body, tail = (rest[: end.start()], rest[end.start() :]) if end else (rest, "")

    def raised(match: re.Match) -> str:
        if line("npm", match["value"]) != release_line:
            return match[0]
        # Keep the selector's lower bound. Raise its upper bound only when the fix is above it.
        selector = match["selector"]
        upper = re.search(r"<(\d[\d.]*)$", selector)
        if upper and version(upper[1]) < version(fix):
            selector = selector[: upper.start(1)] + fix
        return f'  "{name}@{selector}": "^{fix}"'

    pattern = rf'^  "{re.escape(name)}@(?P<selector>[^"]+)": "(?P<value>[^"]+)"$'
    lines = {line("npm", m["value"]) for m in re.finditer(pattern, body, re.M)}
    if release_line in lines:
        body = re.sub(pattern, raised, body, flags=re.M)
    else:
        body = body.rstrip("\n") + f'\n  "{name}@>={release_line} <{fix}": "^{fix}"\n'
        body += "\n" if tail else ""
    return head + marker + body + tail


def raise_floors(unit: dict, files: dict[str, str]) -> dict[str, str]:
    changed = {}
    for target in unit["targets"]:
        if unit["ecosystem"] == "npm":
            text = changed.get(NPM_MANIFEST, files[NPM_MANIFEST])
            changed[NPM_MANIFEST] = set_override(
                text, unit["package"], target["line"], target["fix"]
            )
        else:
            manifest = UV_PROJECTS[target["path"]]
            changed[manifest] = set_constraint(files[manifest], unit["package"], target["fix"])
    return changed


# --- Plan --------------------------------------------------------------------


def open_alerts(repo: str) -> list[dict]:
    query = """.[] | {
      number, severity: .security_advisory.severity, path: .dependency.manifest_path,
      ecosystem: .dependency.package.ecosystem, package: .dependency.package.name,
      range: .security_vulnerability.vulnerable_version_range,
      fix: .security_vulnerability.first_patched_version.identifier}"""
    url = f"repos/{repo}/dependabot/alerts?state=open&per_page=100"
    rows = run("gh", "api", "--paginate", url, "-q", query).splitlines()
    return [json.loads(row) for row in rows]


def held(name: str, today: date) -> str | None:
    hold = json.loads(HOLDS.read_text()).get(name)
    if hold and date.fromisoformat(hold["until"]) > today:
        return f"on hold until {hold['until']}: {hold['reason']}"
    return None


def route(alert: dict, files: dict[str, str], tested: set, include_mobile: bool) -> list[str]:
    """Return the release lines to fix, or raise with the reason a person is needed."""
    if alert["path"] not in LOCKS:
        raise FactoryError(f"{alert['path']} is not a lockfile the factory updates")
    versions = vulnerable(alert, files)
    if not versions:
        return []  # Already fixed on main. GitHub closes the alert when it rescans.
    if not alert["fix"]:
        raise FactoryError("no fixed release yet")
    ecosystem = alert["ecosystem"]
    version(alert["fix"])
    if any(line(ecosystem, v) != line(ecosystem, alert["fix"]) for v in versions):
        raise FactoryError(f"needs a major upgrade, {', '.join(versions)} to {alert['fix']}")
    if reason := held(alert["package"], datetime.now(UTC).date()):
        raise FactoryError(reason)
    if ecosystem == "npm" and not include_mobile:
        if any((alert["package"], v) not in tested for v in versions):
            raise FactoryError("only the mobile app uses it, and CI does not build that app")
    return sorted({line(ecosystem, v) for v in versions})


def make_plan(alerts: list[dict], files: dict[str, str], include_mobile: bool = False) -> dict:
    tested = npm_reachable(files[NPM_LOCK], TESTED_IMPORTER)
    units: dict[tuple[str, str], dict] = {}
    person: list[dict] = []
    for alert in sorted(alerts, key=lambda a: (a["ecosystem"], a["package"], a["number"])):
        try:
            lines = route(alert, files, tested, include_mobile)
        except FactoryError as error:
            person.append({**alert, "reason": str(error)})
            continue
        if not lines:
            continue
        name = alert["package"]
        unit = units.setdefault(
            (alert["ecosystem"], name),
            {"ecosystem": alert["ecosystem"], "package": name, "alerts": [], "targets": []},
        )
        unit["alerts"].append(alert)
        for release_line in lines:
            for target in unit["targets"]:
                if (target["path"], target["line"]) == (alert["path"], release_line):
                    target["fix"] = max(target["fix"], alert["fix"], key=version)
                    break
            else:
                unit["targets"].append(
                    {"path": alert["path"], "line": release_line, "fix": alert["fix"]}
                )
    return {"routine": list(units.values()), "person": person}


# --- Checks ------------------------------------------------------------------


def sources(path: str, text: str) -> set[str]:
    """Hosts that a lockfile downloads from."""
    pattern = r"resolution:.*" if path == NPM_LOCK else r"\b(?:url|registry|git) = .*"
    return {
        host
        for entry in re.findall(pattern, text)
        for host in re.findall(r"https?://[^/\"'}]+", entry)
    }


def npm_publish_time(name: str, release: str) -> str:
    url = f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}"
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)["time"][release]


def problems(
    units: list[dict], before: dict[str, str], after: dict[str, str], min_age_days: int
) -> list[str]:
    """Reasons that a set of regenerated lockfiles must not land."""
    found = []
    for unit in units:
        for alert in unit["alerts"]:
            if left := vulnerable(alert, after):
                found.append(f"{alert['path']} still locks {unit['package']} {', '.join(left)}")
    cutoff = datetime.now(UTC) - timedelta(days=min_age_days)
    for path in LOCKS:
        if before[path] == after[path]:
            continue
        ecosystem = "npm" if path == NPM_LOCK else "pip"
        if extra := sources(path, after[path]) - sources(path, before[path]):
            found.append(f"{path} downloads from a new place: {', '.join(sorted(extra))}")
        old, new = locked(path, before[path]), locked(path, after[path])
        old_lines = defaultdict(set)
        for name, release in old:
            old_lines[name].add(line(ecosystem, release))
        for name, release in sorted(new - old):
            if name not in old_lines:
                found.append(f"{path} adds a new dependency, {name} {release}")
                continue
            if line(ecosystem, release) not in old_lines[name]:
                found.append(f"{path} moves {name} to a new major version, {release}")
                continue
            if ecosystem == "npm":
                published = npm_publish_time(name, release)
            else:
                published = uv_packages(after[path])[name, release]
            if not published or datetime.fromisoformat(published) > cutoff:
                found.append(f"{name} {release} is less than {min_age_days} days old")
    return found


# --- Commands ----------------------------------------------------------------


def run(*command: str, cwd: Path = ROOT, env: dict | None = None) -> str:
    result = subprocess.run(
        command, cwd=cwd, env={**os.environ, **(env or {})}, text=True, capture_output=True
    )
    if result.returncode:
        tail = (result.stderr.strip() or result.stdout.strip())[-1500:]
        raise FactoryError(f"`{' '.join(command[:3])}` failed: {tail}")
    return result.stdout.strip()


def read_files(root: Path = ROOT) -> dict[str, str]:
    return {path: (root / path).read_text() for path in [*LOCKS, *MANIFESTS]}


def write_files(files: dict[str, str]) -> None:
    for path, text in files.items():
        (ROOT / path).write_text(text)


def regenerate(unit: dict, min_age_days: int) -> None:
    if unit["ecosystem"] == "npm":
        age = str(min_age_days * 24 * 60)
        run(
            *("pnpm", "install", "--lockfile-only", "--ignore-scripts"),
            env={"PNPM_CONFIG_MINIMUM_RELEASE_AGE": age, "CI": "1"},
        )
        return
    for target in unit["targets"]:
        # The first fixed release is the smallest change and the one that has aged longest.
        pin = f"{unit['package']}=={target['fix']}"
        run("uv", "lock", "--upgrade-package", pin, cwd=(ROOT / target["path"]).parent)


def resolve(plan: dict, min_age_days: int) -> dict:
    """Update one package at a time, so a package that cannot move never blocks the rest."""
    result: dict = {"accepted": [], "refused": []}
    for unit in plan["routine"]:
        before = read_files()
        try:
            write_files(raise_floors(unit, before))
            regenerate(unit, min_age_days)
            reasons = problems([unit], before, read_files(), min_age_days)
        except FactoryError as error:
            reasons = [str(error)]
        if reasons:
            write_files(before)
            result["refused"].append({"package": unit["package"], "reason": "; ".join(reasons)})
        else:
            result["accepted"].append(unit["package"])
        print(f"{unit['package']}: {'; '.join(reasons) or 'updated'}", flush=True)
    return result


def changes(units: list[dict], before: dict[str, str], after: dict[str, str]) -> str:
    rows = []
    for unit in units:
        moved = {}
        for path in dict.fromkeys(target["path"] for target in unit["targets"]):
            old, new = (
                {v for n, v in locked(path, files[path]) if n == unit["package"]}
                for files in (before, after)
            )
            moved[f"{', '.join(sorted(old - new))} to {', '.join(sorted(new - old))}"] = None
        numbers = ", ".join(str(alert["number"]) for alert in unit["alerts"])
        rows.append(f"- {unit['package']}: {'; '.join(moved)} (Dependabot alerts {numbers})")
    return "\n".join(rows)


def wait_for(check, minutes: int, every: int = 20):
    deadline = time.monotonic() + minutes * 60
    while time.monotonic() < deadline:
        if (answer := check()) is not None:
            return answer
        time.sleep(every)
    return None


def tests_pass(repo: str, branch: str, sha: str) -> bool:
    """Run the same Tests workflow a pull request gets, on this exact commit."""
    run("gh", "workflow", "run", "tests.yml", "--repo", repo, "--ref", branch)
    url = f"repos/{repo}/actions/workflows/tests.yml/runs?head_sha={sha}&event=workflow_dispatch"

    def finished():
        runs = json.loads(run("gh", "api", url))["workflow_runs"]
        return runs[0] if runs and runs[0]["status"] == "completed" else None

    done = wait_for(finished, minutes=45)
    if done:
        print(f"Tests: {done['conclusion']} {done['html_url']}", flush=True)
    return bool(done) and done["conclusion"] == "success"


def deployed(repo: str, sha: str) -> str:
    """Wait for Railway to report on both production services."""

    def reported():
        status = json.loads(run("gh", "api", f"repos/{repo}/commits/{sha}/status"))
        states = {item["context"]: item["state"] for item in status["statuses"]}
        if all(states.get(name) == "success" for name in DEPLOYS):
            return "succeeded"
        if any(states.get(name) in ("failure", "error") for name in DEPLOYS):
            # Railway also reports an error here when a newer push cancels this deploy.
            newer = run("git", "ls-remote", "origin", "refs/heads/main").split()[0] != sha
            return "succeeded" if newer else "failed"
        return None

    return wait_for(reported, minutes=25) or "was not reported within 25 minutes"


def start_run(repo: str, packages: list[str], min_age_days: int) -> None:
    inputs = {
        "packages": " ".join(packages),
        "one_at_a_time": "true",
        "min_age_days": min_age_days,
    }
    fields = [part for key, value in inputs.items() for part in ("-f", f"{key}={value}")]
    run("gh", "workflow", "run", "dependency_factory.yml", "--repo", repo, "--ref", "main", *fields)


def ask_for_help(repo: str, reason: str, run_id: str) -> None:
    """Keep one open issue. GitHub sends no email about a run that another run started."""
    title = "Dependency factory needs help"
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    body = f"{reason}\n\n{server}/{repo}/actions/runs/{run_id}"
    listed = ("--state", "open", "--author", "app/github-actions", "--search", f"{title} in:title")
    query = ("--json", "number", "-q", ".[0].number // empty")
    if number := run("gh", "issue", "list", "--repo", repo, *listed, *query):
        run("gh", "issue", "comment", number, "--repo", repo, "--body", body)
    else:
        owner = repo.split("/")[0]
        fields = ("--title", title, "--body", body, "--assignee", owner)
        run("gh", "issue", "create", "--repo", repo, *fields)


def land(plan: dict, update: Path, repo: str, run_id: str, min_age_days: int) -> str:
    """Move main to a tested commit. Returns the line to report; raises when it must not land."""
    accepted = set(json.loads((update / "result.json").read_text())["accepted"])
    units = [unit for unit in plan["routine"] if unit["package"] in accepted]
    if not units:
        return "Nothing to land."

    # Package managers ran in the resolve job. Take only lockfiles from it, write the floors
    # again here, and repeat every check before anything can reach main.
    before, offered = read_files(), read_files(update)
    after = {**before, **{path: offered[path] for path in LOCKS}}
    for unit in units:
        after.update(raise_floors(unit, after))
    if any(after[path] != offered[path] for path in MANIFESTS):
        raise FactoryError("the resolve job changed more than the version floors")
    if reasons := problems(units, before, after, min_age_days):
        raise FactoryError("; ".join(reasons))
    write_files(after)

    names = [unit["package"] for unit in units]
    count = sum(len(unit["alerts"]) for unit in units)
    subject = f"Fix {count} dependency alert{'s' if count > 1 else ''}: {', '.join(names)}"
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    body = f"{changes(units, before, after)}\n\n{server}/{repo}/actions/runs/{run_id}"
    base = run("git", "rev-parse", "HEAD")
    run("git", "add", "--", *LOCKS, *MANIFESTS)
    run("git", "commit", "-m", subject, "-m", body)
    sha = run("git", "rev-parse", "HEAD")
    branch = f"dependency-factory/{run_id}"
    run("git", "push", "origin", f"{sha}:refs/heads/{branch}")
    try:
        if not tests_pass(repo, branch, sha):
            if len(names) > 1:
                start_run(repo, names, min_age_days)
                return "Tests failed for the group. Trying each package alone."
            raise FactoryError(f"tests failed with the {names[0]} update")
        if run("git", "ls-remote", "origin", "refs/heads/main").split()[0] != base:
            return "main moved while the tests ran. The next run starts from the new main."
        # A plain push: GitHub refuses it unless the required checks passed on this commit.
        run("git", "push", "origin", f"{sha}:refs/heads/main")
    finally:
        # A leftover branch is harmless, so it must not hide what happened above.
        with contextlib.suppress(FactoryError):
            run("git", "push", "origin", "--delete", f"refs/heads/{branch}")
    # Pushes made with the workflow token do not start other workflows.
    run("gh", "workflow", "run", "sync-dev.yml", "--repo", repo, "--ref", "main")
    if (state := deployed(repo, sha)) != "succeeded":
        raise FactoryError(f"landed {sha[:8]}, but the production deploy {state}")
    return f"Landed and deployed {sha[:8]}.\n\n{changes(units, before, after)}"


def report(text: str) -> None:
    print(text, flush=True)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as summary:
            summary.write(text + "\n\n")


def report_plan(plan: dict) -> None:
    routine = [
        f"- {unit['package']}: {len(unit['alerts'])} alert(s), fixed in "
        + ", ".join(dict.fromkeys(target["fix"] for target in unit["targets"]))
        for unit in plan["routine"]
    ]
    reasons = dict.fromkeys(f"- {a['package']}: {a['reason']}" for a in plan["person"])
    report("### Routine\n" + ("\n".join(routine) or "None."))
    report("### Needs a person\n" + ("\n".join(reasons) or "None."))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["plan", "resolve", "land"])
    parser.add_argument("--work", type=Path, required=True, help="folder shared by the commands")
    parser.add_argument("--packages", default="", help="only these, separated by spaces")
    parser.add_argument("--one-at-a-time", action="store_true", help="only the first package")
    parser.add_argument("--include-mobile", action="store_true", help="for a person's own run")
    parser.add_argument("--min-age-days", type=int, default=MIN_AGE_DAYS)
    args = parser.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY", "EmilioEsposito/portfolio")
    plan_file = args.work / "plan.json"
    args.work.mkdir(parents=True, exist_ok=True)

    if args.command == "plan":
        plan = make_plan(open_alerts(repo), read_files(), args.include_mobile)
        if wanted := args.packages.split():
            plan["routine"] = [u for u in plan["routine"] if u["package"] in wanted]
        if args.one_at_a_time:
            plan["later"] = [unit["package"] for unit in plan["routine"][1:]]
            plan["routine"] = plan["routine"][:1]
        plan_file.write_text(json.dumps(plan, indent=1))
        report_plan(plan)
        if path := os.environ.get("GITHUB_OUTPUT"):
            with open(path, "a") as output:
                output.write(f"routine={len(plan['routine'])}\n")
        return 0

    plan = json.loads(plan_file.read_text())
    update = args.work / "update"
    if args.command == "resolve":
        result = resolve(plan, args.min_age_days)
        for path, text in read_files().items():
            (update / path).parent.mkdir(parents=True, exist_ok=True)
            (update / path).write_text(text)
        (update / "result.json").write_text(json.dumps(result))
        refused = [f"- {r['package']}: {r['reason']}" for r in result["refused"]]
        report("### Not updated this time\n" + ("\n".join(refused) or "None."))
        return 0

    run_id = os.environ["GITHUB_RUN_ID"]
    try:
        report(land(plan, update, repo, run_id, args.min_age_days))
    except FactoryError as error:
        report(f"**Stopped:** {error}")
        ask_for_help(repo, str(error), run_id)
        return 1
    finally:
        if later := plan.get("later"):
            start_run(repo, later, args.min_age_days)
    return 0


if __name__ == "__main__":
    sys.exit(main())
