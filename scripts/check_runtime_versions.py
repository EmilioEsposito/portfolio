"""Fail on version drift. On weekly runs, also flag support ending within six months."""

import argparse
import json
import re
import tomllib
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# See docs/RUNTIME.md for vendor schedules. Use the start of the month for CPython.
SUPPORT_END = {
    "Python 3.14": date(2030, 10, 1),
    "Python 3.13": date(2029, 10, 1),
    "Node 26": date(2029, 4, 30),
    "Debian trixie": date(2028, 8, 9),  # End of full support, before LTS.
}


def check_versions(root: Path = ROOT) -> set[str]:
    python = (root / ".python-version").read_text().strip()
    node = (root / ".nvmrc").read_text().strip()
    reader = (root / "scripts/onepassword_dev.py").read_text()
    sdk = re.search(r'^# requires-python = "==(\d+\.\d+)\.\*"$', reader, re.M)
    if not sdk:
        raise ValueError("Pin one Python minor for the isolated 1Password reader")
    uv = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["uv"][
        "required-version"
    ].removeprefix(">=")
    distro = "trixie"

    def check(path: Path, actual: str, expected: str) -> None:
        if actual != expected:
            raise ValueError(f"{path.relative_to(root)}: expected {expected}, found {actual}")

    for project, docker in [
        (root, root / "api/Dockerfile"),
        (root / "apps/sernia_mcp", root / "apps/sernia_mcp/Dockerfile"),
    ]:
        version = project / ".python-version"
        check(version, version.read_text().strip(), python)
        manifest = project / "pyproject.toml"
        data = tomllib.loads(manifest.read_text())
        check(manifest, data["project"]["requires-python"], f">={python}")
        check(manifest, data["tool"]["ruff"]["target-version"], "py" + python.replace(".", ""))
        check(manifest, data["tool"]["uv"]["required-version"], f">={uv}")
        text = docker.read_text()
        check(docker, re.search(r"^FROM (\S+)", text, re.M)[1], f"python:{python}-slim-{distro}")
        check(docker, re.search(r"--from=ghcr.io/astral-sh/uv:(\S+)", text)[1], uv)
    checksums = root / "scripts/node-linux.sha256"
    archives = re.findall(r"^[0-9a-f]{64}  (\S+)$", checksums.read_text(), re.M)
    for arch in ("arm64", "x64"):
        archive = f"node-v{node}-linux-{arch}.tar.xz"
        if archive not in archives:
            raise ValueError(f"Missing SHA-256 for {archive} in {checksums.name}")
    for app in ("web-react-router", "my-expo-app"):
        docker = root / "apps" / app / "Dockerfile"
        check(docker, re.search(r"^FROM (\S+)", docker.read_text(), re.M)[1], f"node:{node}-alpine")
    for manifest in (root / "package.json", root / "apps/web-react-router/package.json"):
        check(manifest, json.loads(manifest.read_text())["engines"]["node"], f">={node}")

    for workflow in (root / ".github/workflows").glob("*.yml"):
        text = workflow.read_text()
        for action, setting in [
            ("setup-python", "python-version-file: .python-version"),
            ("setup-node", "node-version-file: .nvmrc"),
            ("setup-uv", f'version: "{uv}"'),
        ]:
            for step in text.split(f"/{action}@")[1:]:
                if setting not in step.split("- uses:", 1)[0]:
                    raise ValueError(f"{workflow.name}: {action} must use {setting}")
        for given in re.findall(r"uv_version: (\S+)", text):  # for a workflow of another repository
            check(workflow, given, f'"{uv}"')
    return {
        f"Python {python}",
        f"Python {sdk[1]}",
        f"Node {node.split('.')[0]}",
        f"Debian {distro}",
    }


def check_support(runtimes: set[str], today: date) -> None:
    due = []
    for name in sorted(runtimes):
        if name not in SUPPORT_END:
            raise ValueError(f"Add a vendor support date for {name}")
        end = SUPPORT_END[name]
        print(f"{name} support through {end:%B %Y}")
        if end <= today + timedelta(days=183):
            due.append(name)
    if due:
        raise ValueError(f"Plan runtime upgrades now: {', '.join(due)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--support", action="store_true")
    args = parser.parse_args()
    runtimes = check_versions()
    if args.support:
        check_support(runtimes, date.today())
