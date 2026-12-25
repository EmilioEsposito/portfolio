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
        ("claude_review.yml", "claude-review"),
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


def test_only_the_owner_starts_a_review_and_it_can_only_comment():
    config = workflow("claude_review.yml")
    assert config["on"] == {"issue_comment": {"types": ["created"]}}
    assert config["permissions"] == {} and config["cache-mode"] == "none"
    (job,) = config["jobs"].values()
    # Anybody can comment on a public pull request.
    conditions = job["if"].split(" && ")
    assert "github.event.comment.author_association == 'OWNER'" in conditions
    assert "startsWith(github.event.comment.body, '@claude review')" in conditions
    assert "github.event.issue.pull_request" in conditions and "||" not in job["if"]
    assert job["permissions"] == {"contents": "read", "pull-requests": "write"}

    _, fetch, review, post = job["steps"]
    assert all("${{" not in step.get("run", "") for step in job["steps"])
    assert all("secrets." not in str(step) for step in (fetch, post))
    options = review["with"]
    # Without this token the action uses the Claude app's, which can push code.
    assert options["github_token"] == "${{ github.token }}"
    # Options that let other people start a review or bring their code into it.
    assert not {"allowed_non_write_users", "allowed_bots", "allow_fork_prs"} & set(options)
    assert options["claude_args"].splitlines() == [
        "--model opus",
        "--permission-mode dontAsk",
        "--strict-mcp-config",
        # `gh pr comment` could post any file, such as the one with the job's secrets.
        '--allowedTools "mcp__github_inline_comment__create_inline_comment,'
        'Bash(gh pr view:*),Bash(gh pr diff:*)"',
    ]
    # The last step still has to run when the time is over.
    assert int(review["timeout-minutes"]) < int(job["timeout-minutes"])


@pytest.mark.parametrize(
    ("conclusion", "messages", "comment"),
    [
        (
            "success",
            [{"type": "result", "result": "Nothing `blocks` $(this)."}],
            "Nothing `blocks`",
        ),
        ("success", [{"type": "system"}], "did not finish"),
        ("success", None, "did not finish"),
        ("failure", [{"type": "result", "result": "Half a review"}], "did not finish"),
        ("", None, "did not finish"),
    ],
)
def test_a_review_always_ends_with_a_comment(tmp_path, conclusion, messages, comment):
    post = workflow("claude_review.yml")["jobs"]["review"]["steps"][-1]
    assert post["if"] == "${{ !cancelled() }}"
    if messages is not None:
        (tmp_path / "messages.json").write_text(json.dumps(messages))
    result = shell(
        tmp_path,
        post["run"],
        'printf "%s\\n" "$@" > "$STATE"',
        PR="17",
        CONCLUSION=conclusion,
        MESSAGES=str(tmp_path / "messages.json"),
        RUN="https://example.com/run",
    )
    assert result.returncode == 0, result.stderr
    command, body = (tmp_path / "state").read_text().split("--body\n")
    assert command.split() == ["pr", "comment", "17"]
    assert body.startswith("## Claude review\n\n")
    assert comment in body
