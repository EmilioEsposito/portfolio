"""Check the workflow boundary and exercise its actual PR guards without network access."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github/workflows"
HEAD = "a" * 40


def workflow(name: str) -> dict:
    # BaseLoader keeps the YAML 1.2 key "on" and all expressions as strings.
    return yaml.load((WORKFLOWS / name).read_text(), Loader=yaml.BaseLoader)


@pytest.mark.parametrize(
    ("name", "environment"),
    [
        ("neon_workflow.yml", "preview-provisioning"),
        ("automation-policy.yml", "preview-provisioning"),
        ("logfire_investigate.yml", "logfire-routine"),
    ],
)
def test_protected_jobs_run_only_main(name, environment):
    config = workflow(name)
    assert "pull_request" not in config["on"]
    for job in config["jobs"].values():
        assert job["environment"] == environment
        assert "github.ref == 'refs/heads/main'" in job["if"]
        assert "github.event.repository.default_branch == 'main'" in job["if"]
        checkout, *rest = job["steps"]
        assert checkout["uses"].startswith("actions/checkout@")
        assert checkout["with"] == {"ref": "refs/heads/main", "persist-credentials": "false"}
        assert not any("checkout" in step.get("uses", "") for step in rest)


def test_preview_setup_and_cleanup_use_only_the_preview_project():
    config = workflow("neon_workflow.yml")
    assert config["on"]["pull_request_target"] == {
        "branches": ["main"],
        "types": ["opened", "reopened", "synchronize", "closed"],
    }
    job = config["jobs"]["preview"]
    assert "head.repo.full_name == github.repository" in job["if"]
    assert "head.ref != 'dev'" in job["if"]
    assert job["concurrency"]["cancel-in-progress"] == "false"
    assert [step["uses"].split("@")[0] for step in job["steps"] if "uses" in step] == [
        "actions/checkout"
    ]
    for step in job["steps"]:
        assert "${{" not in step.get("run", "")  # event data enters through env only
    setup, cleanup = [
        s for s in job["steps"] if s.get("run") == "python3 scripts/preview_database.py"
    ]
    assert setup["env"]["PR_SHA"] == "${{ steps.target.outputs.sha }}"
    assert setup["if"] == "github.event.action != 'closed'"
    assert cleanup["if"] == "github.event.action == 'closed'"
    for step in (setup, cleanup):
        assert step["env"]["NEON_PROJECT_ID"] == "${{ vars.PREVIEW_NEON_PROJECT_ID }}"
        assert step["env"]["PREVIEW_NEON_PARENT_ID"] == "${{ vars.PREVIEW_NEON_PARENT_ID }}"


def shell(tmp_path, script, gh, **fields):
    for name, body in (("gh", gh), ("sleep", 'echo retry >> "$STATE"')):
        stub = tmp_path / name
        stub.write_text("#!/bin/bash\nset -eu\n" + body)
        stub.chmod(0o755)
    return subprocess.run(
        ["bash", "-eo", "pipefail"],
        input=script,
        text=True,
        capture_output=True,
        timeout=10,
        env={
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GITHUB_REPOSITORY": "test/example",
            "GITHUB_OUTPUT": str(tmp_path / "out"),
            "STATE": str(tmp_path / "state"),
            **fields,
        },
    )


@pytest.mark.parametrize(
    ("action", "changes", "ok"),
    [
        ("opened", {}, True),
        ("synchronize", {"headRefOid": "b" * 40}, False),
        ("synchronize", {"state": "CLOSED"}, False),
        ("reopened", {"isCrossRepository": True}, False),
        ("closed", {"state": "CLOSED"}, True),
        ("closed", {"state": "MERGED"}, True),
        ("closed", {"state": "OPEN"}, False),
        ("closed", {"state": "MERGED", "headRefOid": "b" * 40}, False),
        ("", {"headRefName": "dev"}, False),
        ("", {"baseRefName": "dev"}, False),
        ("", {"isCrossRepository": True}, False),
        ("", {"headRefOid": "invalid"}, False),
        ("", {}, True),
    ],
)
def test_guard_checks_the_live_pr_before_mutation(tmp_path, action, changes, ok):
    steps = workflow("neon_workflow.yml")["jobs"]["preview"]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "target")
    pr = dict(
        state="OPEN",
        isCrossRepository=False,
        headRefName="topic",
        baseRefName="main",
        headRefOid=HEAD,
    )
    result = shell(
        tmp_path,
        script,
        'echo "$PR"',
        PR=json.dumps(pr | changes),
        PR_NUMBER="17",
        ACTION=action,
        GITHUB_EVENT_NAME="pull_request_target" if action else "workflow_dispatch",
        EVENT_SHA=HEAD if action else "",
    )
    assert (result.returncode == 0) == ok, result.stderr
    if ok and action != "closed":
        assert (tmp_path / "out").read_text() == f"sha={HEAD}\n"
    else:
        assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("case", ["ready", "failed"])
def test_pr_ci_waits_for_its_own_trusted_run(tmp_path, case):
    ci = workflow("tests.yml")
    assert "secrets." not in str(ci) and "SEED_BUCKET_" not in str(ci)
    job = ci["jobs"]["preview-ready"]
    assert job["permissions"] == {"actions": "read"}
    assert "environment" not in job
    (step,) = job["steps"]
    title = workflow("neon_workflow.yml")["run-name"]
    assert (
        title.replace(" || inputs.pr_number", "").replace(" || 'refresh'", "")
        == step["env"]["TARGET"]
    )
    target = f"Preview 17 opened {HEAD} 2026-12-22T12:00:00Z"
    old = {"id": 1, "display_title": target + " old", "conclusion": "success"}
    new = {
        "id": 2,
        "display_title": target,
        "conclusion": "failure" if case == "failed" else "success",
    }
    result = shell(
        tmp_path,
        step["run"],
        """if [[ -f "$STATE" ]]; then
             echo "$FINISHED"
           else
             echo "$OLD"
           fi""",
        TARGET=target,
        OLD=json.dumps({"workflow_runs": [old]}),
        FINISHED=json.dumps({"workflow_runs": [old, new]}),
    )
    assert (result.returncode == 0) == (case != "failed"), result.stderr
    state = tmp_path / "state"
    assert state.read_text() == "retry\n"


def test_integration_has_one_manual_entry_and_always_releases_resources():
    config = workflow("integration-preview.yml")
    assert set(config["on"]) == {"workflow_dispatch"}
    assert config["permissions"] == {"contents": "read", "pull-requests": "read"}
    job = config["jobs"]["preview"]
    assert job["environment"] == "preview-provisioning"
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert job["concurrency"] == {"group": "portfolio-integration", "cancel-in-progress": "false"}
    checkout, verify, deploy, hold, clean = job["steps"]
    assert checkout["with"] == {"ref": "refs/heads/main", "persist-credentials": "false"}
    assert "secrets." not in str((checkout, verify, hold, job["env"]))
    assert "INTEGRATION_APPROVERS" in verify["env"]["APPROVERS"]
    assert clean["if"] == "always() && steps.deploy.outcome != 'skipped'"
    for step, action in zip(
        (verify, deploy, hold, clean), ("verify", "start", "hold", "stop"), strict=True
    ):
        assert step["run"] == f"python3 scripts/integration_preview.py {action}"
