"""The rules for a change that an agent wrote. No AI is involved here.

A change that breaks a rule goes back to the worker. A change that keeps them all can still wait for
the owner: because of its files, which .github/CODEOWNERS decides, or because of its packages, which
OWNERS_PACKAGE decides.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import textwrap
import tomllib

import factory  # the lockfile checks and GitHub helpers that both lanes use

# These packages decide who gets in, what waits for an approval, or what is sent to people.
OWNERS_PACKAGE = re.compile(
    "clerk|auth(?!or)|jose|jwt|cookie|cryptography|itsdangerous|fastapi|starlette|key-value"
    "|svix|standardwebhooks|twilio|web-?push|vapid|http-ece|google-api|dompurify"
    "|mcp|modelcontextprotocol|pydantic-ai|^ai$|^@ai-sdk/"
)
# These steer CI, other coding agents or Git, so a small edit can matter more than it looks. A
# .gitattributes file, for example, can keep other files out of the diff.
STEERING = set(
    ".github .claude .codex .agents .vscode .mcp.json agents.md claude.md codeowners "
    ".gitattributes .gitmodules".split()
)
# Where package.json and pyproject.toml keep versions. The rest of those files are settings.
VERSIONS = (
    "dependencies devDependencies optionalDependencies peerDependencies project.requires-python "
    "project.dependencies dependency-groups tool.uv.constraint-dependencies"
).split()
# Characters that a page does not show, so two names can look the same. Many emoji end with
# U+FE0F, so that one is fine after anything that is not plain ASCII.
HIDDEN = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f"
    "\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ufe00-\ufe0e\ufeff\uffa0\ufff0-\ufffb"
    "\udc80-\udcff\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
    "|(?<![^\x00-\x7f])\ufe0f"
)


class Problem(Exception):
    """Something the worker has to fix: a line that says what, and often a longer text for it."""


def check_change(base: str, commit: str) -> tuple[list[str], list[str]]:
    """Refuse what a reader cannot see in the change, and check the lockfiles for them.

    Return what changes in the lockfiles, and any reasons why the owner has to decide.
    """
    # Only into Git's store, so nothing the agent wrote is on disk where it could run.
    factory.run("git", "fetch", "--depth=1", "origin", base, commit)
    refused, owner = check_files(base, commit)
    moves = []
    for path in factory.LOCKS:
        old, new = (factory.run("git", "show", f"{at}:{path}") + "\n" for at in (base, commit))
        if old != new:
            try:
                found = check_lockfile(path, old, new)
            except factory.FactoryError as error:
                refused.append(str(error))
                continue
            for collected, more in zip((refused, moves, owner), found, strict=True):
                collected += more
    if refused:
        raise Problem(f"A program refuses this change: {'; '.join(refused[:10])}.")
    # The two Python lockfiles have packages in common.
    return list(dict.fromkeys(moves)), list(dict.fromkeys(owner))


def check_files(base: str, commit: str) -> tuple[list[str], list[str]]:
    """Return what is refused, and why the owner has to decide."""
    refused, owner = [], []
    diff = ("git", "diff", "--no-renames")
    patch = subprocess.run(
        [*diff, "--binary", base, commit], cwd=factory.ROOT, capture_output=True, check=True
    )
    for line in patch.stdout.decode(errors="surrogateescape").split("\n"):
        if line == "GIT binary patch":
            refused.append("it has a binary file")
        elif line.startswith("+") and (hidden := HIDDEN.search(line)):
            refused.append(f"it adds a hidden character: {ascii(line[: hidden.end()][-60:])}")

    # Git prints each file as ":<old mode> <new mode> ...", then its path.
    files = factory.run(*diff, "--raw", "-z", base, commit).split("\0")
    for entry, path in zip(files[::2], files[1::2], strict=False):
        if HIDDEN.search(path) or not path.isprintable():
            refused.append(f"{ascii(path)} has a hidden character in its name")
        if entry.split()[1] not in ("100644", "100755", "000000"):  # 000000 is a deleted file
            refused.append(f"{path} is a link, not a file")
        if not STEERING.isdisjoint(path.lower().split("/")):
            refused.append(f"{path} steers CI, agents or Git, so a person has to change it")
        # CODEOWNERS leaves some of these files open, because a new version is no reason to wait.
        if path.endswith(("package.json", "pyproject.toml", factory.NPM_MANIFEST)):
            try:
                if "000000" in entry or settings(path, base) != settings(path, commit):
                    owner.append(f"`{path}` changes more than versions")
            except ValueError as error:
                refused.append(f"{path} cannot be read: {error}")
    return refused, owner


def settings(path: str, at: str) -> object:
    """What a version file says besides versions, such as scripts, test options or sources."""
    text = factory.run("git", "show", f"{at}:{path}") + "\n"
    if path == factory.NPM_MANIFEST:
        return re.sub(r"(?m)^overrides:\n(?:(?:[ #].*)?\n)*", "", text)
    data = json.loads(text) if path.endswith(".json") else tomllib.loads(text)
    for place in VERSIONS:
        *parents, key = place.split(".")
        part = data
        for name in parents:
            part = part.get(name, {})
        part.pop(key, None)
    return data


def check_lockfile(path: str, old: str, new: str) -> tuple[list[str], list[str], list[str]]:
    """Return what is refused, what changes, and why the owner has to decide.

    This compares each changed package with npm or PyPI, so it shows that a release is real, but not
    that we need it.
    """
    npm, moves, owner = path == factory.NPM_LOCK, [], []
    check = factory.check_npm if npm else factory.check_uv
    refused = factory.too_new(check(old, new, routine=False), factory.MIN_AGE_DAYS)
    before, after = (factory.locked(path, text) for text in (old, new))
    changed, tested, repointed = before ^ after, before | after, {}
    if npm:
        tested = {p for t in (old, new) for p in factory.npm_reachable(t, factory.TESTED_IMPORTER)}
        repointed = factory.npm_repointed(old, new)
        refused += factory.npm_misplaced(old, new)
    for package in sorted({name for name, _ in changed} | repointed.keys()):
        was, now = (sorted(v for name, v in known if name == package) for known in (before, after))
        if was != now:
            moves.append(f"{package} {', '.join(was) or 'new'} → {', '.join(now) or 'removed'}")
        moves += repointed.get(package, [])
        if reason := factory.held(package):
            refused.append(f"{package} is {reason}")
        if not was:
            owner.append(f"`{package}` is a new package")
        elif OWNERS_PACKAGE.search(package):
            owner.append(f"`{package}` has to do with sign-in, approvals or messages")
        elif any(name == package for name, _ in changed - tested):
            owner.append(f"`{package}` changes outside the web app, where no test covers it")
    return refused, moves, owner


def check_tests(repo: str, commit: str) -> None:
    """Wait for the tests on the pull request, and give the worker their log if they fail."""
    done = factory.finished_tests(repo, commit)
    if not done:
        raise factory.FactoryError("the tests did not finish")
    if done["conclusion"] == "success":
        return
    log = ""
    with contextlib.suppress(factory.FactoryError):  # a run that was cancelled has no log
        log = factory.run("gh", "run", "view", str(done["id"]), "--repo", repo, "--log-failed")
    # Each line starts with the names of its job and its step.
    end = "\n".join(line.split("\t")[-1] for line in log.splitlines()[-150:])
    end = textwrap.indent(end[-12_000:], "> ")
    raise Problem("The tests on the pull request fail.", f"The end of their log:\n\n{end}")
