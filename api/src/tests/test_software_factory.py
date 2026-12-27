"""Offline checks for what the software factory relies on in this repository.

Its code is in https://github.com/EmilioEsposito/software-factory, with the tests for that.
"""

import re
import subprocess
import tomllib
from datetime import date
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
FOLDER = ROOT / ".github/software-factory"
SETTINGS = tomllib.loads((FOLDER / "settings.toml").read_text())
PYTHON, TESTED_APPS = SETTINGS["updates"]["python"], SETTINGS["updates"]["tested_apps"]


def workflow(name: str) -> dict:
    # BaseLoader keeps the YAML 1.2 key "on" and all expressions as strings.
    return yaml.load((ROOT / f".github/workflows/{name}.yml").read_text(), Loader=yaml.BaseLoader)


def test_githubs_list_shows_the_factorys_workflows_together():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        if "EmilioEsposito/software-factory/.github/" in path.read_text():
            assert workflow(path.stem)["name"].startswith("factory-"), path.name


def test_all_parts_follow_the_factorys_main():
    for name in ("factory-dependencies", "factory-agent-task", "factory-errors"):
        config = workflow(name)
        assert config["on"].keys() <= {"schedule", "workflow_dispatch"}
        assert config["permissions"] == {}
        # Tests on a pull request can load a cache from main, so outside code must not write one.
        assert config["cache-mode"] == "none"
        (job,) = config["jobs"].values()
        assert job.keys() == {"permissions", "uses", "with", "secrets"}
        # This token starts runs and writes in the issue. For the agents' workflow, the factory
        # gives the rest only to a job that attaches screenshots and runs nothing of an agent.
        writes = {scope for scope, access in job["permissions"].items() if access == "write"}
        more = {"contents", "pull-requests"} if name == "factory-agent-task" else set()
        assert writes - {"actions", "id-token", "issues"} == more
        shared = f"EmilioEsposito/software-factory/.github/workflows/{name}.yml"
        assert job["uses"] == f"{shared}@main"


def test_a_label_or_a_retry_starts_the_agents():
    config = workflow("factory-issues")
    # Others can comment, too. The factory checks who wrote the issue, and takes only the owner's
    # `retry` on an issue that it opened itself.
    events = {"issues": {"types": ["labeled"]}, "issue_comment": {"types": ["created"]}}
    assert config["on"] == events
    assert config["permissions"] == {} and config["cache-mode"] == "none"
    (job,) = config["jobs"].values()
    assert job == {
        "permissions": {"actions": "write", "contents": "read", "issues": "write"},
        "uses": "EmilioEsposito/software-factory/.github/workflows/factory-issues.yml@main",
    }


def test_the_agents_get_one_task_after_the_other():
    config = workflow("factory-agent-task")
    assert set(config["on"]) == {"workflow_dispatch"}
    assert config["run-name"] == "${{ inputs.title }}", "the factory looks for a task by this name"
    # Without `max`, GitHub drops all waiting tasks but the newest one.
    assert config["concurrency"]["queue"] == "max"
    assert config["concurrency"]["cancel-in-progress"] == "false"


def test_the_settings_name_what_is_there():
    files = subprocess.run(
        ["git", "ls-files", "*uv.lock"], cwd=ROOT, text=True, capture_output=True, check=True
    )
    assert sorted(str(Path(folder, "uv.lock")) for folder in PYTHON) == files.stdout.split()
    assert TESTED_APPS == ["apps/web-react-router"], "CI does not build the mobile app"
    assert all((ROOT / folder).is_dir() for folder in SETTINGS["errors"]["folders"])


def test_a_package_on_hold_has_a_date_and_a_reason():
    """The factory refuses anything else, and then nothing runs until somebody corrects it."""
    for hold in SETTINGS["holds"].values():
        assert {name: type(value) for name, value in hold.items()} == {"until": date, "reason": str}


def test_the_agents_can_reach_what_the_setup_downloads():
    """These scripts prepare the worker's container. It does without the GitHub CLI."""
    scripts = (
        ".github/software-factory/container.sh",
        ".claude/setup_remote.sh",
        "scripts/setup-remote-python.sh",
        "scripts/setup-remote-node.sh",
        "scripts/install-pnpm.cjs",
        "apps/sernia_mcp/trust/bootstrap-pip.sh",
    )
    text = "".join((ROOT / script).read_text() for script in scripts)
    needed = set(re.findall(r"https://([\w.-]+)", text)) - {"github.com"}
    always = {"registry.npmjs.org", "pypi.org", "files.pythonhosted.org"}
    assert needed and needed <= {*always, *SETTINGS["agents"]["allowed_hosts"]}


def test_the_packages_that_wait_for_the_owner():
    names = set(re.findall(r"(?m)^  '?(@?[^@'\s]+)@", (ROOT / "pnpm-lock.yaml").read_text()))
    for folder in PYTHON:
        locked = tomllib.loads((ROOT / folder / "uv.lock").read_text())["package"]
        names |= {package["name"] for package in locked}
    # Who gets in, what needs an approval, and what is sent to people.
    owners = {
        *("@clerk/react-router", "@clerk/backend", "clerk-backend-api", "authlib", "pyjwt"),
        *("joserfc", "cryptography", "itsdangerous", "cookie", "dompurify", "starlette", "fastapi"),
        *("mcp", "fastmcp", "pydantic-ai-slim", "ai", "@ai-sdk/react"),
        *("twilio", "svix", "pywebpush", "google-auth", "google-api-python-client"),
    }
    others = {
        *("class-variance-authority", "soupsieve", "minimatch", "zod", "vite", "tailwindcss"),
        *("react", "react-router", "pypdf", "sqlalchemy", "httpx"),
    }
    assert owners | others <= names
    # Nothing here uses these now, but they would have to wait, too.
    owners |= {"@modelcontextprotocol/sdk", "jose"}
    waits = re.compile("|".join(SETTINGS["agents"]["owner_packages"]))
    assert {name for name in owners | others if waits.search(name)} == owners


def test_the_files_that_do_not_wait_for_the_owner():
    lines = (ROOT / ".github/CODEOWNERS").read_text().splitlines()
    rules = [line.split() for line in lines if line and not line.startswith("#")]
    assert rules[0] == ["*", f"@{SETTINGS['owner']}"], "a new folder waits by default"
    # The last line that matches a file counts, and a line without a name frees it.
    free = {path.removeprefix("/") for path, *owners in rules if not owners}
    versions = {"pnpm-lock.yaml", "pnpm-workspace.yaml", "package.json"}
    versions |= {f"{app}/package.json" for app in TESTED_APPS}
    versions |= {
        str(Path(folder, file)) for folder in PYTHON for file in ("uv.lock", "pyproject.toml")
    }
    assert free == versions and all((ROOT / path).is_file() for path in free)


@pytest.mark.parametrize(
    ("name", "job"), [("tests", "preview-ready"), ("neon_workflow", "preview")]
)
def test_a_branch_that_nobody_has_read_gets_no_preview(name, job):
    for prefix in ("dependency-factory/", "factory-agent/"):
        rule = f"!startsWith(github.event.pull_request.head.ref, '{prefix}')"
        assert rule in workflow(name)["jobs"][job]["if"]


def test_ci_checks_what_production_installs():
    """uv.lock can leave out a package that the app needs, and the dev group can hide that."""
    install = "uv sync --locked --no-dev"
    assert f"\nRUN {install} " in (ROOT / "api/Dockerfile").read_text()
    steps = workflow("tests")["jobs"]["pytest"]["steps"]
    runs = [step["run"] for step in steps if "uv sync" in step.get("run", "")]
    assert runs == [f"{install}\nuv pip check\n", "uv sync --locked"]


def test_ci_builds_both_images():
    """Neither agent builds them, because both are told that the tests do."""
    images = workflow("tests")["jobs"]["images"]
    assert images["if"] == "github.event_name == 'pull_request'"  # also when a bot opened it
    assert "continue-on-error" not in images
    # All four steps must be unconditional, including for automated updates.
    assert images["steps"][1:] == [
        {"run": "docker build -t portfolio-api -f api/Dockerfile ."},
        {
            "run": "docker run --rm -i --network none portfolio-api python - < scripts/check_runtime_tls.py"
        },
        {"run": "scripts/check_api_startup.sh portfolio-api"},
        {"run": "docker build -f apps/web-react-router/Dockerfile ."},
    ]
    for agent in ("worker.md", "reviewer.md"):
        assert "both production images" in " ".join((FOLDER / agent).read_text().split())


SYSTEM = [
    "sudo apt-get update",
    "sudo apt-get install -y ca-certificates",
    "sudo sh apps/sernia_mcp/trust/distrust-emsign.sh",
]
NODE = ["node scripts/check-node-trust.cjs"]
TOOLS = [
    "sh apps/sernia_mcp/trust/bootstrap-pip.sh python",
    "python apps/sernia_mcp/trust/check_python_trust.py --require-uv",
]


@pytest.mark.parametrize(
    ("job", "runs"),
    [
        ("resolve", [*SYSTEM, *NODE, *TOOLS]),
        ("task", [*SYSTEM, *TOOLS]),
        ("investigate", SYSTEM),
    ],
)
def test_each_job_checks_its_certificates_first(tmp_path, job, runs):
    for name in ("sudo", "sh", "node", "python"):
        stub = tmp_path / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*"\n[ "{name} $*" != "$FAILS" ]\n')
        stub.chmod(0o755)

    def prepare(fails: str):
        return subprocess.run(
            ["/bin/sh", FOLDER / "prepare.sh", job],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin", "FAILS": fails},
            text=True,
            capture_output=True,
        )

    done = prepare("nothing")
    assert (done.returncode, done.stdout.splitlines()) == (0, runs)
    for number, command in enumerate(runs, 1):
        stopped = prepare(command)
        assert stopped.returncode and stopped.stdout.splitlines() == runs[:number]
