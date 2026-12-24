#!/usr/bin/env python3
"""Fix routine Dependabot alerts and land them on main without a person.

The workflow runs three commands, each in a job with only the access it needs:

  plan     reads the open alerts and sorts them: routine, for the agent, or for a person
  resolve  raises version floors and regenerates the lockfiles, one package at a time
  land     checks the result again, opens a pull request, and merges it when Tests pass

Only the standard library is used, so nothing the factory updates runs inside `plan` or
`land`. README.md beside this file has the rules and the reasons for them.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import hashlib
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
# The parts of pnpm-lock.yaml that an update may change.
NPM_CHANGING = ("overrides:", "importers:", "packages:", "snapshots:")
# Every line that pnpm writes in these sections, by indentation. Nothing else is accepted, so
# reading the file line by line gives the same answer as pnpm's own YAML parser.
_NAME = r"(?:'[^'\"\\:\s]+'|[\w.^~][\w./@()+=^~-]*)"
_NPM = r"(?:@[a-z0-9~-][a-z0-9._~-]*/)?[A-Za-z0-9~-][A-Za-z0-9._~-]*"  # an npm package name
_PACKAGE = rf"(?:'{_NPM}'|(?!-){_NPM})"
_TOKEN = r"(?:'[^'\"\\\s]+'|[\w.^~][\w./@()+=^~:-]*)"  # a version, or a `link:` path
_RANGE = r"(?:'[^'\"\\]+'|[\w.^~][\w./@()+=^~:<>|* -]*)"
_MAP = r"\{(?:[^{}'\"#]|'[^'\"]*')*\}"
_LIST = r"\[(?:[^\[\]'\"#]|'[^'\"]*')*\]"
# A message in quotes, or without, or `|` with the message on the more indented lines below it.
_TEXT = r"(?:'(?:[^']|'')*'|\"(?:[^\"\\]|\\.)*\"|\|2?[+-]?|[^\s\-?:,\[\]{}#&*!|=>'\"%@`].*)"
NPM_LINES = {
    "overrides:": {2: rf"{_RANGE}: {_TOKEN}"},
    "importers:": {
        2: rf"{_NAME}:",
        4: r"(?:dependencies|devDependencies|optionalDependencies):",
        6: rf"{_PACKAGE}:",
        8: rf"specifier: {_RANGE}|version: {_TOKEN}",
    },
    "packages:": {
        2: rf"{_NAME}:",
        4: rf"(?:resolution|engines): {_MAP}|(?:cpu|os|libc): {_LIST}|hasBin: true"
        rf"|deprecated: {_TEXT}|(?:peerDependencies|peerDependenciesMeta|bundledDependencies):",
        6: rf"{_PACKAGE}: {_RANGE}|{_PACKAGE}:|- {_PACKAGE}",
        8: r"optional: true",
    },
    "snapshots:": {
        2: rf"{_NAME}:(?: \{{\}})?",
        4: r"(?:dependencies|optionalDependencies|transitivePeerDependencies):|optional: true",
        6: rf"{_PACKAGE}: {_NAME}|- {_PACKAGE}",
    },
}
PYPI = {"registry": "https://pypi.org/simple"}
UV_FILE = {"url", "hash", "size", "upload-time"}
UV_FIELDS = {
    *("name", "version", "source", "resolution-markers", "sdist", "wheels"),
    *("dependencies", "optional-dependencies"),
}
NAMES = {
    "npm": _NPM,
    "pip": r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?",
}
LOCKS = [*UV_PROJECTS, NPM_LOCK]
MANIFESTS = [*UV_PROJECTS.values(), NPM_MANIFEST]
# Characters that pnpm writes as an escape, because some readers take them for a line break.
CONTROL = re.compile("[\x00-\x09\x0b-\x1f\x7f-\xa0\u2028\u2029\ufeff]")
# CI builds and tests this app. Nothing in CI builds the mobile app.
TESTED_IMPORTER = "apps/web-react-router"
MIN_AGE_DAYS = 3
DEPLOYS = ("portfolio - fastapi", "portfolio - react-router")
AGENT = "factory_agent.yml"  # the workflow that gives a task to the agent
MAX_PULLS = 5  # how many pull requests of the agent may wait for the owner


class FactoryError(Exception):
    """A package or run that must not land, with the reason to show."""


class MajorUpgrade(FactoryError):
    """The fix is in another major version, so code may have to change with it."""


# --- Versions ----------------------------------------------------------------


def version(text: str) -> tuple[int, ...]:
    """Parse a plain numeric version. Anything else needs a person."""
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)*", text):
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


def npm_accepts(spec: str, release: str) -> bool:
    """Whether an npm range, such as `^1.2.3 || >=4 <6`, includes a version."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", release):
        # Only a range that names a prerelease of the same version accepts one.
        same = rf"([~^=]|>=)?({re.escape(release.split('-')[0])}-[\w.-]+)"
        named = filter(None, (re.fullmatch(same, choice.strip()) for choice in spec.split("||")))
        return any(
            release == match[2]
            or (match[1] in ("~", "^", ">=") and order(release) > order(match[2]))
            for match in named
        )
    found = tuple(map(int, release.split(".")))
    for choice in spec.replace("~>", "~").split("||"):
        choice = re.sub(r"(\S+)\s+-\s+(\S+)", r">=\1 <=\2", choice)
        clauses = re.sub(r"([<>=~^])\s+", r"\1", choice).split() or ["*"]
        if all(_clause_accepts(clause, found) for clause in clauses):
            return True
    return False


def _clause_accepts(clause: str, found: tuple[int, ...]) -> bool:
    """One part of an npm range, such as `>=4` or `^1.2`. A missing number means any."""
    forms = (
        r"\d+\.\d+\.\d+(-[\w.-]+)?(?:\+[\w.-]+)?"  # 1.2.3 and 1.2.3-rc.1
        r"|\d+\.\d+(?:\.[xX*])?"  # 1.2 and 1.2.x
        r"|(?:\d+|[xX*])(?:\.[xX*]){0,2}"  # 1, 1.x and *
    )
    match = re.fullmatch(rf"([~^]|[<>]?=?)v?({forms})", clause)
    if not match:
        return False
    sign, prerelease = match[1], match[3]
    given = [int(n) for n in re.match(r"[\d.]*", match[2])[0].split(".") if n]
    if not given:
        return sign not in ("<", ">")

    def after(place: int) -> tuple[int, ...]:
        return (*given[:place], given[place] + 1, 0, 0)[:3]

    last = len(given) - 1
    low = (*given, 0, 0)[:3]
    end = low if prerelease else after(last)
    if sign == "~":
        end = after(min(1, last))
    elif sign == "^":
        end = after(next((place for place, n in enumerate(given) if n), last))
    if sign.startswith(">"):
        return found >= (low if sign == ">=" else end)
    if sign.startswith("<"):
        return found < (end if sign == "<=" else low)
    return low <= found < end


def npm_overlap(one: str, other: str) -> bool:
    """Whether some version is in both npm ranges.

    The lowest one is where one of the ranges starts: zero, a version that the range names, or
    the next one after it.
    """
    starts = {(0, 0, 0)}
    for named in re.findall(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", f"{one} {other}"):
        major, minor, patch = (int(number or 0) for number in named)
        starts |= {(major, minor, patch), (major, minor, patch + 1)}
        starts |= {(major, minor + 1, 0), (major + 1, 0, 0)}
    return any(
        npm_accepts(one, release) and npm_accepts(other, release)
        for release in (".".join(map(str, start)) for start in starts)
    )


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


def order(text: str) -> tuple:
    """A sort key that also places prereleases, such as 0.66b2, before their release."""
    match = re.match(r"[0-9]+(\.[0-9]+)*", text)
    if not match:
        raise FactoryError(f"version {text} is not understood")
    rest = text[match.end() :].lower()
    parts = re.findall(r"([a-z]*)[.-]?([0-9]*)", rest)
    suffix = tuple((word, int(number or 0)) for word, number in parts if word or number)
    return version(match[0]), not rest or rest.startswith((".post", "+")), suffix


# --- Lockfiles ---------------------------------------------------------------


def uv_packages(text: str) -> set[tuple[str, str]]:
    packages = tomllib.loads(text)["package"]
    return {(package["name"], package.get("version", "")) for package in packages}


def _split_key(key: str) -> tuple[str, str]:
    """`@scope/name@1.2.3(peer@4)` becomes (`@scope/name`, `1.2.3`)."""
    name, _, rest = key.split("(")[0].rpartition("@")
    return name, rest


def npm_sections(text: str) -> list[tuple[str, str]]:
    """Each line that starts in the first column, with the text below it."""
    above, *parts = re.split(r"^(\S.*)$", text, flags=re.M)
    if above or CONTROL.search(text):
        raise FactoryError(f"{NPM_LOCK} has text in an unknown form")
    sections = list(zip(parts[::2], parts[1::2], strict=True))
    for title, body in sections:
        deepest, message = 2, False
        for raw in filter(None, body.split("\n")) if title in NPM_LINES else ():
            indent = len(raw) - len(raw.lstrip(" "))
            if message and indent >= 6:
                continue
            message = raw.startswith("    deprecated: |")
            form = NPM_LINES[title].get(indent)
            if not form or indent > deepest or not re.fullmatch(form, raw[indent:]):
                raise FactoryError(f"{NPM_LOCK} has a line in an unknown form: {raw[:80]!r}")
            deepest = indent + 2
    return sections


def npm_entries(text: str) -> dict[str, str]:
    """Map each key under `packages:` to its fields."""
    entries: dict[str, str] = {}
    _, *parts = re.split(r"^  (\S.*):$", dict(npm_sections(text))["packages:"], flags=re.M)
    for key, fields in zip(parts[::2], parts[1::2], strict=True):
        key = key.strip("'")
        if key in entries:
            raise FactoryError(f"{NPM_LOCK} lists {key} twice")
        entries[key] = fields.strip("\n")
    return entries


def npm_packages(text: str) -> set[tuple[str, str]]:
    return {_split_key(key) for key in npm_entries(text)}


def npm_graph(text: str, title: str, field: str = "version") -> dict[str, dict[str, str]]:
    """Map each owner under `importers:` or `snapshots:` to its dependencies' snapshot keys.

    For an app, the field `specifier` gives the ranges that it asks for instead.
    """
    graph: dict[str, dict[str, str]] = {}
    owner = group = name = ""
    for raw in filter(None, dict(npm_sections(text))[title].split("\n")):
        indent = len(raw) - len(raw.lstrip(" "))
        key, _, value = raw.strip().removesuffix(" {}").partition(": ")
        key, value = key.removesuffix(":").strip("'"), value.strip("'")
        if key in {2: graph, 6: graph.get(owner, {})}.get(indent, ()):
            raise FactoryError(f"{NPM_LOCK} lists {key} twice")
        if indent == 2:
            owner, graph[key] = key, {}
        elif indent == 4:
            group = key
        elif indent == 6 and group != "transitivePeerDependencies":
            name, graph[owner][key] = key, value
        elif key == field:
            graph[owner][name] = value
    for owner, targets in graph.items():
        for name, value in list(targets.items()):
            if not value:
                raise FactoryError(f"{NPM_LOCK} has no {field} of {name} for {owner}")
            plain = "@" not in value.split("(")[0].lstrip("@") and not value.startswith("link:")
            if plain and field == "version":
                targets[name] = f"{name}@{value}"
    return graph


def npm_reachable(text: str, importer: str) -> set[tuple[str, str]]:
    """Every (name, version) installed for one workspace package."""
    graph = npm_graph(text, "snapshots:")
    roots = list(npm_graph(text, "importers:").get(importer, {}).values())
    if not roots:
        raise FactoryError(f"{importer} is not in {NPM_LOCK}")
    seen: set[str] = set()
    while roots:
        node = roots.pop()
        if node not in seen and not node.startswith("link:"):
            seen.add(node)
            roots.extend(graph[node].values())
    return {_split_key(node) for node in seen}


def npm_repointed(before: str, after: str) -> dict[str, list[str]]:
    """Packages that now load in another version somewhere, where both were locked already.

    No package changes then, so a list of the packages that move does not show it.
    """
    loaded: dict = defaultdict(lambda: (set(), set()))
    for index, text in enumerate((before, after)):
        for title in ("importers:", "snapshots:"):
            for owner, needs in npm_graph(text, title).items():
                for name, target in needs.items():
                    if not target.startswith("link:"):
                        # pnpm locks a package once for each set of peers. Take those together.
                        loaded[owner.split("(")[0], name][index].add(_split_key(target))
    known, found = npm_packages(before) & npm_packages(after), defaultdict(list)
    for owner, name in sorted(loaded):
        was, now = loaded[owner, name]
        if was and now and was != now and was ^ now <= known:
            new, old = (
                ", ".join(sorted(v if package == name else f"{package}@{v}" for package, v in keys))
                for keys in (now, was)
            )
            for package in {package for package, _ in was ^ now}:  # An alias can load another one.
                found[package].append(f"{owner} uses {name} {new} instead of {old}")
    return found


def locked(path: str, text: str) -> set[tuple[str, str]]:
    return npm_packages(text) if path == NPM_LOCK else uv_packages(text)


def lock_name(name: str) -> str:
    """A Python package's name as uv.lock has it. GitHub and people also write `PyJWT`."""
    return re.sub(r"[-_.]+", "-", name).lower()


def vulnerable(alert: dict, files: dict[str, str]) -> list[str]:
    packages = locked(alert["path"], files[alert["path"]])
    return sorted(v for n, v in packages if n == alert["package"] and in_range(v, alert["range"]))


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
    if not re.fullmatch(NAMES[unit["ecosystem"]], unit["package"]):
        raise FactoryError(f"{unit['package']!r} is not a package name")
    for target in unit["targets"]:
        version(target["fix"])  # These values are written into a file, so check them first.
        if unit["ecosystem"] == "npm":
            text = changed.get(NPM_MANIFEST, files[NPM_MANIFEST])
            changed[NPM_MANIFEST] = set_override(
                text, unit["package"], target["line"], target["fix"]
            )
        else:
            manifest = UV_PROJECTS[target["path"]]
            changed[manifest] = set_constraint(files[manifest], unit["package"], target["fix"])
    return changed


def unit_id(unit: dict) -> str:
    """`npm:vite`. A name alone is not enough, because npm and PyPI share some names."""
    return f"{unit['ecosystem']}:{unit['package']}"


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


def held(name: str) -> str | None:
    for package, hold in json.loads(HOLDS.read_text()).items():
        active = date.fromisoformat(hold["until"]) > datetime.now(UTC).date()
        if active and lock_name(package) == lock_name(name):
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
    if reason := held(alert["package"]):
        raise FactoryError(reason)
    if ecosystem == "npm" and not include_mobile:
        if any((alert["package"], v) not in tested for v in versions):
            raise FactoryError("only the mobile app uses it, and CI does not build that app")
    if any(line(ecosystem, v) != line(ecosystem, alert["fix"]) for v in versions):
        raise MajorUpgrade(f"needs a major upgrade, {', '.join(versions)} to {alert['fix']}")
    return sorted({line(ecosystem, v) for v in versions})


def make_plan(alerts: list[dict], files: dict[str, str], include_mobile: bool = False) -> dict:
    tested = npm_reachable(files[NPM_LOCK], TESTED_IMPORTER)
    units: dict[tuple[str, str], dict] = {}
    agent: list[dict] = []
    person: list[dict] = []
    for alert in sorted(alerts, key=lambda a: (a["ecosystem"], a["package"], a["number"])):
        if alert["ecosystem"] == "pip":
            alert = {**alert, "package": lock_name(alert["package"])}
        try:
            lines = route(alert, files, tested, include_mobile)
        except FactoryError as error:
            lane = agent if isinstance(error, MajorUpgrade) else person
            lane.append({**alert, "reason": str(error)})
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
    return {"routine": list(units.values()), "agent": agent, "person": person}


# --- The agent ---------------------------------------------------------------


def agent_task(alerts: list[dict], why: str) -> tuple[str, str]:
    """A title and a task for the agent, from the alerts for one package.

    The agents cannot open the alerts, so the task lists their facts. It leaves out their text,
    because strangers write that. A range cannot carry any: `in_range` has read each one to its
    end, and it accepts only comparison signs and plain numbers.
    """
    package, fix = alerts[0]["package"], max((alert["fix"] for alert in alerts), key=version)
    listed = "\n".join(
        f"- Alert {alert['number']} ({alert['severity']}) for {alert['path']}: "
        f"affects `{alert['range']}`, first fixed in {alert['fix']}"
        for alert in alerts
    )
    return f"Upgrade `{package}` to {fix}", (
        f"Dependabot reports a vulnerable `{package}`. These facts are copied from its alerts:\n\n"
        f"{listed}\n\n"
        f"The first release with every fix is {fix}. {why}\n\n"
        f"Move it to {fix} or later everywhere in those lockfiles, together with any package "
        "that holds it back, and change the code that the new version breaks. The version "
        "floors are `overrides` in pnpm-workspace.yaml for npm, and `constraint-dependencies` "
        "in the pyproject.toml beside each uv.lock for Python."
    )


def agent_tasks(alerts: list[dict]) -> list[tuple[str, str]]:
    """One task for each package that needs a major upgrade, the most severe first."""
    packages = defaultdict(list)
    for alert in sorted(
        alerts, key=lambda a: ("critical", "high", "medium", "low").index(a["severity"])
    ):
        packages[alert["ecosystem"], alert["package"]].append(alert)
    why = "That is a new major version, so read what it changed."
    return [agent_task(found, why) for found in packages.values()]


def is_upgrade(title: str) -> bool:
    """Whether a task, or its pull request, is one that `agent_task` made."""
    return title.startswith("Upgrade `")


def ask_agent(repo: str, tasks: list[tuple[str, str]]) -> str | None:
    """Start the agent on the first task that it has not had this month, if it is free.

    It is free when it is not running and has fewer than MAX_PULLS pull requests open. An upgrade
    also waits for the one before it, because both would change the same lockfiles.
    """
    if os.environ.get("AGENT_IS_ON") != "true" or not tasks:
        return None
    # A stranger can give a branch in a fork any name, and a run that a pull request starts any
    # title. So only our own branches count, and only runs that somebody started on purpose.
    since = (datetime.now(UTC) - timedelta(days=30)).date()
    recent = ("--workflow", AGENT, "--event", "workflow_dispatch", "--created", f">={since}")
    fields = ("--json", "displayTitle,status", "--limit", "100")
    runs = json.loads(run("gh", "run", "list", "--repo", repo, *recent, *fields))
    fields = ("--json", "title,headRefName,isCrossRepository", "--limit", "100")
    pulls = [
        pull["title"]
        for pull in json.loads(run("gh", "pr", "list", "--repo", repo, *fields))
        if pull["headRefName"].startswith("factory-agent/") and not pull["isCrossRepository"]
    ]
    had = {entry["displayTitle"] for entry in runs}
    upgrading = any(is_upgrade(title) for title in pulls)
    waiting = [
        (title, task)
        for title, task in tasks
        if title not in had and not (upgrading and is_upgrade(title))
    ]
    if not waiting or any(entry["status"] != "completed" for entry in runs):
        return None
    if len(pulls) >= MAX_PULLS:
        # An alert stays open on GitHub, but nothing else keeps an error in front of the owner.
        why = f"waits until one of the agents' {MAX_PULLS} open pull requests is merged or closed"
        if errors := [f"{title} {why}" for title, _ in waiting if not is_upgrade(title)]:
            ask_for_help(repo, os.environ["GITHUB_RUN_ID"], *errors)
        return None
    title, task = waiting[0]
    texts = ("-f", f"title={title}", "-f", f"task={task}")
    run("gh", "workflow", "run", AGENT, "--repo", repo, "--ref", "main", *texts)
    return title


# --- Checks ------------------------------------------------------------------


@functools.cache
def fetch(url: str) -> dict:
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return json.load(response)
        except (OSError, ValueError) as error:
            reason = error
            time.sleep(2 * attempt)
    raise FactoryError(f"{url} could not be read: {reason}")


def npm_release(name: str, release: str) -> tuple[dict, str]:
    """The manifest and publish time from the npm registry."""
    data = fetch(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
    try:
        return data["versions"][release], data["time"][release]
    except KeyError:
        raise FactoryError(f"{name} {release} is not in the npm registry") from None


def pypi_release(name: str, release: str) -> dict[tuple[str, str], str]:
    """Map each (url, hash) of a release to its upload time on PyPI."""
    data = fetch(f"https://pypi.org/pypi/{name}/{release}/json")
    return {
        (file["url"], f"sha256:{file['digests']['sha256']}"): file["upload_time_iso_8601"]
        for file in data["urls"]
    }


def installs_on_servers(file: str) -> bool:
    """Whether a file is a wheel for Linux on x86-64 and the Python version that runs this."""
    if not file.endswith(".whl"):
        return False
    python, abi, system = file.removesuffix(".whl").rsplit("-", 3)[1:]
    minors = range(sys.version_info.minor + 1)
    usable = {"py3", f"cp3{minors[-1]}", *(f"py3{minor}" for minor in minors)}
    if abi == "abi3":
        usable |= {f"cp3{minor}" for minor in minors}
    linux = "linux" in system and "x86_64" in system
    return not usable.isdisjoint(python.split(".")) and (system == "any" or linux)


def check_uv(before: str, after: str, routine: bool = True) -> dict[tuple[str, str], str]:
    """Match every changed package against PyPI. Return when each one was uploaded.

    The agent's changes are not routine. They may change our own projects and the settings. Tests
    compares those with pyproject.toml, through `uv sync --locked` and `uv pip check`.
    """
    old, new = tomllib.loads(before), tomllib.loads(after)
    for data in (old, new):
        data["manifest"].pop("constraints", None)  # `uv sync --locked` checks this part.
    if routine and {**old, "package": 0} != {**new, "package": 0}:
        raise FactoryError("changes settings in uv.lock")
    # Without a wheel, uv builds a package from source with tools that no lockfile names. A
    # package that only Windows uses has no wheel for our servers, and they never install it.
    with_wheel = {
        package["name"]
        for package in old["package"]
        if any(installs_on_servers(file.get("url", "")) for file in package.get("wheels", []))
    }
    ours = [(p["name"], p["source"]) for p in old["package"] if p["source"] != PYPI]
    uploaded = {}
    for package in new["package"]:
        if package in old["package"]:
            continue
        name, release = package["name"], package.get("version", "")
        if not re.fullmatch(r"[\w.+!-]*", release):
            raise FactoryError(f"{name} has a version that is not one")
        if not routine and (name, package["source"]) in ours:
            continue
        files = [*package.get("wheels", []), *filter(None, [package.get("sdist")])]
        if package["source"] != PYPI or not files:
            raise FactoryError(f"{name} {release} does not come from PyPI")
        if not package.keys() <= UV_FIELDS or any(file.keys() - UV_FILE for file in files):
            raise FactoryError(f"{name} {release} is locked in an unknown form")
        published = pypi_release(name, release)
        locked_files = {(file.get("url"), file.get("hash")) for file in files}
        if not locked_files <= set(published):
            raise FactoryError(f"{name} {release} has a file that PyPI does not list for it")
        usable = {file for file in published if installs_on_servers(file[0])}
        if name in with_wheel and (not usable or usable - locked_files):
            raise FactoryError(f"{name} {release} is locked without a wheel for our servers")
        uploaded[name, release] = max(published[file] for file in locked_files)
    return uploaded


def npm_systems(body: str) -> dict[str, set[str]]:
    """The Node versions, systems and processors that a package's entry says it supports."""
    parts = re.compile(r"(?:'[^']*'|[^,'])+")
    return {
        field: {part.strip(" ") for part in parts.findall(values)}
        for field, values in re.findall(r"^    (engines|cpu|os|libc): .(.*).$", body, re.M)
    }


def npm_listed_systems(manifest: dict) -> dict[str, set[str]]:
    """The same from npm, with quotes where pnpm writes them, because quotes change the meaning."""

    def text(value: str) -> str:
        plain = r"(?![\d_]*\.?[\d_]*$)[\w^~.<](?:[\w.^~<>=|*+/ -]*[\w.^~<>=|*+/-])?"
        return value if re.fullmatch(plain, value) else f"'{value}'"

    listed = {field: set(map(text, manifest.get(field) or ())) for field in ("cpu", "os", "libc")}
    engines = manifest.get("engines") or {}
    listed["engines"] = {f"{text(n)}: {text(spec)}" for n, spec in engines.items() if spec != "*"}
    return listed


def npm_follows(target: str, then: str) -> bool:
    """Whether a dependency kept its version, or moved forward within its major version."""
    if target.startswith("link:") or then.startswith("link:"):
        return target == then
    (package, release), (old_package, old_release) = _split_key(target), _split_key(then)
    if package != old_package or line("npm", release) != line("npm", old_release):
        return False
    return release == old_release or order(release) > order(old_release)


def npm_needs(key: str) -> tuple[dict[str, list[str]], set[str], set[str]]:
    """What a release asks for on npm: ranges by name, peers, and the names it must have."""
    manifest, _ = npm_release(*_split_key(key))

    def field(name: str) -> dict:
        return manifest.get(name) or {}

    own, optional = field("dependencies"), field("optionalDependencies")
    ranges = {name: [f[name] for f in (own, optional) if name in f] for name in {**own, **optional}}
    about = field("peerDependenciesMeta")
    peers = {*field("peerDependencies"), *about} - ranges.keys()
    bundled = field("bundleDependencies") or field("bundledDependencies")
    may_lack = {*(own if bundled is True else bundled)}
    may_lack |= {name for name in about if about[name].get("optional")}
    return ranges, peers, {*ranges, *field("peerDependencies")} - may_lack


def npm_overrides(text: str) -> dict[str, list[tuple[str, str]]]:
    """For each package with overrides: the range that each one is for, and what replaces it."""
    overrides = defaultdict(list)
    for raw in filter(None, dict(npm_sections(text)).get("overrides:", "").split("\n")):
        selector, _, spec = raw.strip().rpartition(": ")
        found = re.fullmatch(rf"({_NPM})(?:@(.*))?", selector.strip("'"))
        # `a>b` is an override for one parent. It is not used here, so its package is refused.
        if found and not re.search(r"[^ |@]>", found[0]):
            overrides[found[1]].append((found[2] or "*", spec.strip("'")))
    return overrides


def npm_matches(name: str, spec: str, target: str, overrides: dict[str, list]) -> bool:
    """Whether a locked dependency is what a manifest asks for, or what an override asks for."""
    package, release = _split_key(target)
    if alias := re.fullmatch(rf"npm:({_NPM})(?:@(.*))?", spec):
        return package == alias[1] and npm_accepts(alias[2] or "*", release)
    # Like pnpm, use an override only when the range it is for overlaps the one asked for.
    replaced = [new for old, new in overrides[name] if npm_overlap(old, spec)]
    return package == name and any(npm_accepts(r, release) for r in (spec, *replaced))


def check_dependencies(before: str, after: str) -> None:
    """Walk both lockfiles side by side, from the apps down.

    A lockfile also decides which copy of a package loads where, so a real package in the
    wrong place could still move an app to another major version. Every dependency must keep
    its version or move forward within its major version. Where that cannot be compared,
    because the package that needs it is new or changed, it must be what npm lists.
    """
    old_apps, new_apps = (npm_graph(text, "importers:") for text in (before, after))
    names = [{app: needs.keys() for app, needs in g.items()} for g in (old_apps, new_apps)]
    if names[0] != names[1]:
        raise FactoryError(f"{NPM_LOCK} changes which packages the apps ask for")
    old = {**npm_graph(before, "snapshots:"), **old_apps}
    new = {**npm_graph(after, "snapshots:"), **new_apps}
    overrides = npm_overrides(after)
    pairs: list[tuple[str, str | None]] = [(app, app) for app in new_apps]
    seen = set()
    while pairs:
        now, was = pair = pairs.pop()
        if pair in seen or now.startswith("link:"):
            continue
        seen.add(pair)
        needs, had = new[now], old[was] if was else {}
        owner = now.split("(")[0]
        changed = was is None or owner != was.split("(")[0]
        if changed or needs.keys() != had.keys():
            ranges, peers, required = npm_needs(owner)
            if missing := required - needs.keys():
                raise FactoryError(f"{owner} is locked without {min(missing)}, which it needs")
        for name, target in needs.items():
            then, locked_as = had.get(name), target.split("(")[0]
            follows = then is not None and npm_follows(target, then)
            # Peers, and needs that pnpm adds to old packages itself, have no version on npm.
            if then and (not changed or name not in ranges):
                if not follows:
                    was_as = then.split("(")[0]
                    raise FactoryError(f"{owner} moves {name} from {was_as} to {locked_as}")
            elif not any(npm_matches(name, r, target, overrides) for r in ranges.get(name, ())):
                if name not in peers or _split_key(target)[0] != name:
                    raise FactoryError(
                        f"{owner} gets {locked_as} as {name}, which npm does not list"
                    )
            pairs.append((target, then if follows else target if target in old else None))


def npm_misplaced(before: str, after: str) -> list[str]:
    """Dependencies that are not what the app or the package they belong to asks for.

    An agent may move anything to another major version, so the walk above does not fit its changes.
    But a lockfile can also give a package a copy that it never asked for, or take one away, and
    then no version in the list of packages changes.
    """
    overrides, found = npm_overrides(after), []
    asked = npm_graph(after, "importers:", "specifier")
    for app, needs in npm_graph(after, "importers:").items():
        for name, target in needs.items():
            spec = asked[app][name]
            if not target.startswith("link:") and not npm_matches(name, spec, target, overrides):
                found.append(f"{app} asks for {name} {spec} and gets {target.split('(')[0]}")
    old = npm_graph(before, "snapshots:")
    for key, needs in npm_graph(after, "snapshots:").items():
        if old.get(key) == needs:
            continue
        owner = key.split("(")[0]
        ranges, _, required = npm_needs(owner)
        for name in sorted(required - needs.keys()):
            found.append(f"{owner} is locked without {name}, which it needs")
        for name, target in needs.items():
            # Peers, and needs that pnpm adds to a package itself, have no version on npm.
            fits = _split_key(target)[0] == name
            if name in ranges:
                fits = any(npm_matches(name, spec, target, overrides) for spec in ranges[name])
            if not fits:
                locked_as = target.split("(")[0]
                found.append(f"{owner} gets {locked_as} as {name}, which npm does not list")
    return list(dict.fromkeys(found))  # A package can be there twice, with other peers.


def check_npm(before: str, after: str, routine: bool = True) -> dict[tuple[str, str], str]:
    """Match every changed package against npm. Return when each one was published.

    The agent's changes are not routine: they may change what the apps ask for, and move a
    package to another major version.
    """
    old, new = npm_sections(before), npm_sections(after)
    if [title for title, _ in old] != [title for title, _ in new] or any(
        was != now
        for (title, was), (_, now) in zip(old, new, strict=True)
        if title not in NPM_CHANGING
    ):
        raise FactoryError(f"changes settings in {NPM_LOCK}")
    # pnpm joins a package's two entries, so a package must be in both sections or neither.
    snapshots = npm_graph(after, "snapshots:")
    if {key.split("(")[0] for key in snapshots} != set(npm_entries(after)):
        raise FactoryError(f"{NPM_LOCK} has packages and snapshots that do not match")
    # pnpm installs any folder that a `link:` names, so an app keeps only the links it had.
    had = npm_graph(before, "importers:")
    for owner, targets in [*npm_graph(after, "importers:").items(), *snapshots.items()]:
        needed = {
            target
            for name, target in targets.items()
            if not target.startswith("link:") or had.get(owner, {}).get(name) != target
        }
        if missing := needed - set(snapshots):
            raise FactoryError(f"{owner} depends on {min(missing)}, which is not locked")
    if routine:
        check_dependencies(before, after)
    entries, published = npm_entries(before), {}
    for key, body in npm_entries(after).items():
        if entries.get(key) == body:
            continue
        name, release = _split_key(key)
        found = re.match(r"    resolution: \{integrity: (sha512-[A-Za-z0-9+/]{86}==)\}(\n|$)", body)
        if key != f"{name}@{release}" or not found or body.count("\n    resolution:"):
            raise FactoryError(f"{key} is locked in an unknown form")
        manifest, when = npm_release(name, release)
        if found[1] != manifest["dist"].get("integrity"):
            raise FactoryError(f"{key} does not have the hash that npm lists for it")
        # pnpm skips an optional package that does not support this system, and then another copy
        # can load. It does not always write `libc`, and a missing line skips nothing.
        if not npm_systems(body).items() <= npm_listed_systems(manifest).items():
            raise FactoryError(f"{key} does not have the engines and systems that npm lists for it")
        published[name, release] = when
    return published


def too_new(published: dict[tuple[str, str], str], min_age_days: int) -> list[str]:
    cutoff = datetime.now(UTC) - timedelta(days=min_age_days)
    return [
        f"{name} {release} is less than {min_age_days} days old"
        for (name, release), when in sorted(published.items())
        if datetime.fromisoformat(when) > cutoff
    ]


def problems(
    units: list[dict], before: dict[str, str], after: dict[str, str], min_age_days: int
) -> list[str]:
    """Reasons that a set of regenerated lockfiles must not land."""
    found = []
    for path in LOCKS:
        if before[path] == after[path]:
            continue
        ecosystem, check = ("npm", check_npm) if path == NPM_LOCK else ("pip", check_uv)
        published = check(before[path], after[path])
        old, new = locked(path, before[path]), locked(path, after[path])
        lines: dict = defaultdict(lambda: defaultdict(lambda: (set(), set())))
        for index, packages in enumerate((old, new)):
            for name, release in packages:
                lines[name][line(ecosystem, release)][index].add(release)
        known = {name for name, _ in old}
        for name in sorted({name for name, _ in new ^ old}):
            if reason := held(name):
                found.append(f"{path} moves {name}, which is {reason}")
            for release_line, (was, now) in lines[name].items():
                if now and name not in known:
                    found.append(f"{path} adds a new dependency, {name} {', '.join(now)}")
                elif now and not was:
                    found.append(f"{path} moves {name} to a new major version, {release_line}")
                elif now and any(
                    pick(map(order, now)) < pick(map(order, was)) for pick in (min, max)
                ):
                    found.append(f"{path} moves {name} back to an older version")
        found += too_new(published, min_age_days)
    for unit in units:
        for alert in unit["alerts"]:
            if left := vulnerable(alert, after):
                found.append(f"{alert['path']} still locks {unit['package']} {', '.join(left)}")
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
        name, before = unit_id(unit), read_files()
        try:
            write_files(raise_floors(unit, before))
            regenerate(unit, min_age_days)
            reasons = problems([unit], before, read_files(), min_age_days)
        except Exception as error:  # Registry data can be in any form.
            reasons = [str(error) or type(error).__name__]
        if reasons:
            write_files(before)
            waiting = all(
                reason.endswith("days old") or "NO_MATURE_MATCHING_VERSION" in reason
                for reason in reasons
            )
            result["refused"].append(
                {"package": name, "reason": "; ".join(reasons), "waiting": waiting}
            )
        else:
            result["accepted"].append(name)
        print(f"{name}: {'; '.join(reasons) or 'updated'}", flush=True)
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
        rows.append(f"- `{unit['package']}`: {'; '.join(moved)} (Dependabot alerts {numbers})")
    return "\n".join(rows)


def wait_for(check, minutes: int, every: int = 20):
    """Ask until there is an answer. An error counts only if it is still there at the end."""
    deadline, failed = time.monotonic() + minutes * 60, None
    while time.monotonic() < deadline:
        try:
            if (answer := check()) is not None:
                return answer
            failed = None
        except FactoryError as error:
            failed = error
        time.sleep(every)
    if failed:
        raise failed
    return None


def main_commit() -> str:
    return run("git", "ls-remote", "origin", "refs/heads/main").split()[0]


def stuck(plan: dict, update: Path) -> list[str]:
    """Packages the resolve job refused for a reason that waiting will not fix."""
    try:
        refused = json.loads((update / "result.json").read_text())["refused"]
    except (OSError, ValueError):
        return []
    names = {entry["package"] for entry in refused if not entry["waiting"]}
    return [unit_id(unit) for unit in plan["routine"] if unit_id(unit) in names]


def as_bot(token: str, *command: str) -> str:
    """Act as one of our two GitHub Apps. CI does not count for what the workflow token does."""
    return run(*command, env={"GH_TOKEN": token})


def finished_tests(repo: str, sha: str) -> dict | None:
    """Wait for the Tests run that the pull request started on this commit, and return it."""
    url = f"repos/{repo}/actions/workflows/tests.yml/runs?head_sha={sha}&event=pull_request"

    def finished():
        runs = json.loads(run("gh", "api", url))["workflow_runs"]
        return runs[0] if runs and runs[0]["status"] == "completed" else None

    done = wait_for(finished, minutes=45)
    if done:
        print(f"Tests: {done['conclusion']} {done['html_url']}", flush=True)
    return done


def merge(repo: str, pull: str, sha: str, subject: str, body: str, token: str) -> str:
    """Squash the tested commit into main, and return the new commit there.

    GitHub refuses it if main has moved, or if the branch has another commit by now.
    """
    number = pull.rsplit("/", 1)[1]
    path = f"repos/{repo}/pulls/{number}"
    exact = ("-f", "merge_method=squash", "-f", f"sha={sha}")
    text = ("-f", f"commit_title={subject} (#{number})", "-f", f"commit_message={body}")

    def merged():
        found = json.loads(run("gh", "api", path))
        if found["merged"]:  # The last try worked, and only its answer got lost.
            return found["merge_commit_sha"]
        put = ("gh", "api", "-X", "PUT", f"{path}/merge", *exact, *text)
        return json.loads(as_bot(token, *put))["sha"]

    return wait_for(merged, minutes=2)  # GitHub can need a moment to count finished checks.


def deployed(repo: str, sha: str) -> str:
    """Wait for Railway to report on both production services."""

    def reported():
        status = json.loads(run("gh", "api", f"repos/{repo}/commits/{sha}/status"))
        states = {item["context"]: item["state"] for item in status["statuses"]}
        if all(states.get(name) == "success" for name in DEPLOYS):
            return "succeeded"
        if any(states.get(name) in ("failure", "error") for name in DEPLOYS):
            # Railway also reports an error here when a newer push cancels this deploy.
            return "succeeded" if main_commit() != sha else "failed"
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


def ask_for_help(repo: str, run_id: str, *reasons: str) -> None:
    """Keep one open issue, and write each reason in it once.

    GitHub sends no email about a run that another run started.
    """
    title = "Software factory needs help"
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    # A reason can quote a hostile lockfile, so it is short and cannot leave the code block.
    short = [reason.replace("`", "'")[:500] for reason in reasons]
    listed = ("--state", "open", "--author", "app/github-actions", "--search", f"{title} in:title")
    fields = ("--json", "number,body,comments")
    issues = json.loads(run("gh", "issue", "list", "--repo", repo, *listed, *fields))[:1]
    known = [text["body"] for issue in issues for text in (issue, *issue["comments"])]
    new = "\n".join(reason for reason in short if all(reason not in text for text in known))
    if not new:
        return
    body = f"```text\n{new}\n```\n\n{server}/{repo}/actions/runs/{run_id}"
    if issues:
        run("gh", "issue", "comment", str(issues[0]["number"]), "--repo", repo, "--body", body)
    else:
        owner = repo.split("/")[0]
        texts = ("--title", title, "--body", body, "--assignee", owner)
        run("gh", "issue", "create", "--repo", repo, *texts)


def land(plan: dict, update: Path, repo: str, run_id: str, min_age_days: int) -> str:
    """Merge the update once Tests pass. Returns the line to report, or raises to ask for help."""
    if not (update / "result.json").exists():
        raise FactoryError("the resolve job did not finish")
    accepted = set(json.loads((update / "result.json").read_text())["accepted"])
    units = [unit for unit in plan["routine"] if unit_id(unit) in accepted]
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

    names = [unit_id(unit) for unit in units]
    count = sum(len(unit["alerts"]) for unit in units)
    # Backticks, because GitHub reads a scoped name such as @hono/x as a person to notify.
    listed = [f"`{unit['package']}`" for unit in units[:3]]
    listed += [f"{len(units) - 3} more"] if len(units) > 3 else []
    subject = f"Fix {count} dependency alert{'s' if count > 1 else ''}: {', '.join(listed)}"
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    body = f"{changes(units, before, after)}\n\n{server}/{repo}/actions/runs/{run_id}"
    moved = "main moved during this run. The next run starts from the new main."
    base = run("git", "rev-parse", "HEAD")
    if main_commit() != base:
        return moved
    run("git", "add", "--", *LOCKS, *MANIFESTS)
    run("git", "commit", "-m", subject, "-m", body)
    sha = run("git", "rev-parse", "HEAD")
    branch = f"dependency-factory/{run_id}"
    run("git", "push", "origin", f"{sha}:refs/heads/{branch}")
    worker, reviewer = os.environ["WORKER_TOKEN"], os.environ["REVIEWER_TOKEN"]
    try:
        to_main = ("--repo", repo, "--base", "main", "--head", branch)
        pull = as_bot(worker, "gh", "pr", "create", *to_main, "--title", subject, "--body", body)
        tests = finished_tests(repo, sha)
        if not tests or tests["conclusion"] != "success":
            if len(names) > 1:
                start_run(repo, names, min_age_days)
                return f"Tests failed for the group in {pull}. Trying each package alone."
            why = "The update alone fails the tests, so code has to change with it."
            if ask_agent(repo, [agent_task(units[0]["alerts"], why)]):
                return f"Tests failed with the {names[0]} update in {pull}. The agent has it now."
            raise FactoryError(f"tests failed with the {names[0]} update")
        # `main` needs an approval from somebody who did not push the change.
        reviews = f"repos/{repo}/pulls/{pull.rsplit('/', 1)[1]}/reviews"
        rules = f"{server}/{repo}/tree/main/.github/dependency-factory#what-it-lands"
        passed = (
            f"No AI model read this. The update follows [the rules]({rules}) and passed the tests."
        )
        approval = ("-f", "event=APPROVE", "-f", f"commit_id={sha}", "-f", f"body={passed}")
        as_bot(reviewer, "gh", "api", reviews, *approval)
        try:
            landed = merge(repo, pull, sha, subject, body, reviewer)
        except FactoryError:
            if main_commit() != base:
                return moved
            raise
    finally:
        # Deleting the branch closes a pull request that did not merge. A leftover branch is
        # harmless, so a failure here must not hide what happened above.
        with contextlib.suppress(FactoryError):
            run("git", "push", "origin", "--delete", f"refs/heads/{branch}")
    if (state := deployed(repo, landed)) != "succeeded":
        raise FactoryError(f"merged {pull}, but the production deploy {state}")
    return f"Merged and deployed {pull}\n\n{changes(units, before, after)}"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def report(text: str) -> None:
    print(text, flush=True)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a") as summary:
            summary.write(text + "\n\n")


def report_plan(plan: dict) -> None:
    routine = [
        f"- {unit_id(unit)}: {len(unit['alerts'])} alert(s), fixed in "
        + ", ".join(dict.fromkeys(target["fix"] for target in unit["targets"]))
        for unit in plan["routine"]
    ]
    report("### Routine\n" + ("\n".join(routine) or "None."))
    for title, lane in (("Needs a major upgrade", "agent"), ("Needs a person", "person")):
        reasons = dict.fromkeys(f"- {a['package']}: {a['reason']}" for a in plan[lane])
        report(f"### {title}\n" + ("\n".join(reasons) or "None."))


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
        if typed := args.packages.split():
            # On npm, `web.tool` and `web-tool` are two packages. On PyPI they are one.
            wanted = {"npm": {*typed}, "pip": {lock_name(name) for name in typed}}
            plan["routine"] = [
                unit
                for unit in plan["routine"]
                if wanted[unit["ecosystem"]] & {unit_id(unit), unit["package"]}
            ]
        if args.one_at_a_time:
            plan["later"] = [unit_id(unit) for unit in plan["routine"][1:]]
            plan["routine"] = plan["routine"][:1]
        plan_file.write_text(json.dumps(plan, indent=1))
        report_plan(plan)
        # On a day with nothing routine, one of the major upgrades goes to the agent.
        if not plan["routine"] and not args.packages:
            if title := ask_agent(repo, agent_tasks(plan["agent"])):
                report(f"Asked the agent for: {title}")
        if path := os.environ.get("GITHUB_OUTPUT"):
            with open(path, "a") as output:
                output.write(f"routine={len(plan['routine'])}\n")
                output.write(f"commit={run('git', 'rev-parse', 'HEAD')}\n")
                output.write(f"plan_sha256={digest(plan_file)}\n")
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
    # The resolve job could have replaced this artifact, so match it to the plan job's output.
    if digest(plan_file) != os.environ["PLAN_SHA256"]:
        ask_for_help(repo, run_id, "the plan changed after it was made")
        return 1
    failed = ""
    try:
        report(land(plan, update, repo, run_id, args.min_age_days))
    except Exception as error:  # Nobody watches these runs, so any failure must be reported.
        # On one line, so that text from a lockfile cannot start a line of the job's log.
        failed = " ".join(str(error).split()) or type(error).__name__
        report(f"**Stopped:** {failed}")
        ask_for_help(repo, run_id, failed)
    finally:
        if later := plan.get("later"):
            start_run(repo, later, args.min_age_days)
    if names := stuck(plan, update):
        ask_for_help(repo, run_id, f"could not update {', '.join(names)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
