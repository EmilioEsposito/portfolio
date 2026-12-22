"""Exercise the integration run with disposable signing keys and no network."""

import base64
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import integration_preview as controller
import request_integration as request

SHA = "1" * 40
ENV = {
    "PR_NUMBER": "8",
    "PR_SHA": SHA,
    "GITHUB_RUN_ATTEMPT": "1",
    "RAILWAY_ENV_ID": "test-integration",
    "RAILWAY_PROJECT_ID": "project",
    "RAILWAY_FASTAPI_SERVICE_ID": "api",
}


@pytest.fixture
def setup(monkeypatch, tmp_path):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(controller, "current", lambda: True)


def test_signature_is_short_lived_and_specific_to_the_revision(setup, monkeypatch, tmp_path):
    path = str(tmp_path / "test")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)
    key = Path(path + ".pub").read_text()
    stamp = int(time.time())
    monkeypatch.setenv("ISSUED", str(stamp))
    proof = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", path, "-n", request.NAMESPACE],
        input=request.message(8, SHA, stamp),
        capture_output=True,
        check=True,
    )
    monkeypatch.setenv("APPROVAL", base64.b64encode(proof.stdout).decode())
    monkeypatch.setenv("APPROVERS", "portfolio " + key)
    controller.authorize()
    for name, value in [
        ("PR_NUMBER", "9"),
        ("PR_SHA", "2" * 40),
        ("ISSUED", str(stamp - 1000)),
        ("APPROVERS", ""),
        ("GITHUB_RUN_ATTEMPT", "2"),
    ]:
        with monkeypatch.context() as m:
            m.setenv(name, value)
            with pytest.raises((subprocess.CalledProcessError, RuntimeError)):
                controller.authorize()
    monkeypatch.setattr(controller, "current", lambda: False)
    with pytest.raises(RuntimeError):
        controller.authorize()


def environment():
    return {
        "projectId": "project",
        "name": "integration",
        "isEphemeral": False,
        "deploymentTriggers": {"edges": []},
        "serviceInstances": {
            "edges": [
                {"node": {"serviceId": svc, "serviceName": name, "cronSchedule": None}}
                for svc, name in [("api", "fastapi"), ("web", "react-router")]
            ]
        },
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "production"},
        {"isEphemeral": True},
        {"projectId": "other"},
        {"deploymentTriggers": {"edges": [{"node": {"id": "auto"}}]}},
        {"serviceInstances": {"edges": []}},
    ],
)
def test_refuse_unrelated_or_automatic_target(setup, changes, monkeypatch):
    monkeypatch.setattr(controller, "query", lambda *_: {"environment": environment() | changes})
    with pytest.raises(RuntimeError):
        controller.services()


def test_deploy_exact_commit_and_clean_only_owned_resources(setup, monkeypatch):
    issued = []
    removed = []

    def mock(doc, args):
        if "environment(id:" in doc:
            return {"environment": environment()}
        if "serviceInstanceDeployV2" in doc:
            assert args["sha"] == SHA and args["id"] == "test-integration"
            issued.append(args["service"])
            return {"serviceInstanceDeployV2": args["service"] + "-deployment"}
        if "deploymentRemove" in doc:
            removed.append(args["id"])
            return {"deploymentRemove": True}
        return {
            "deployment": {
                "id": args["id"],
                "status": "SUCCESS",
                "serviceId": args["id"].split("-")[0],
                "environmentId": "test-integration",
                "projectId": "project",
                "meta": {"commitHash": SHA},
            }
        }

    monkeypatch.setattr(controller, "query", mock)
    monkeypatch.setattr(controller.db, "branches", lambda name: ({}, None))
    monkeypatch.setattr(controller.db, "provision", lambda *a, **kw: {"id": "br-test"})
    monkeypatch.setattr(controller.db, "binding", lambda child, sha: {"PR_DATABASE_COMMIT": sha})
    update = MagicMock()
    delete = MagicMock()
    monkeypatch.setattr(controller.db, "upsert", update)
    monkeypatch.setattr(controller.db, "neon", delete)

    monkeypatch.setattr(controller, "probe", lambda _: {"status": "healthy", "offers": [{}]})
    controller.start()
    assert issued == ["api", "web"]
    update.assert_called_once_with({"PR_DATABASE_COMMIT": SHA})
    monkeypatch.setattr(controller.db, "branches", lambda name: ({}, {"id": "br-different"}))
    with pytest.raises(RuntimeError):
        controller.stop()
    delete.assert_not_called()
    assert set(removed) == {"api-deployment", "web-deployment"}
    monkeypatch.setattr(controller.db, "branches", lambda name: ({}, {"id": "br-test"}))
    controller.stop()
    delete.assert_called_once_with("/branches/br-test", "DELETE")
