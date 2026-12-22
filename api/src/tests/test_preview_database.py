"""Run the preview controller against synthetic provider metadata and URLs only."""

import io
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

import pytest

from api.src.database.preview_binding import check_preview_database

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import preview_database as preview

SHA = "a" * 40
NAME = "preview-pr-17"
HOST = "ep-preview.region.aws.neon.tech"
RUNTIME = {"RAILWAY_ENVIRONMENT_NAME": "portfolio-pr-17", "RAILWAY_GIT_COMMIT_SHA": SHA}
PARENT = {
    "id": "br-dedicated",
    "name": "preview-base",
    "current_state": "ready",
    "project_id": "project",
    "protected": True,
    "default": True,
}
CHILD = {
    **PARENT,
    "name": NAME,
    "id": "br-preview",
    "parent_id": "br-dedicated",
    "init_source": "parent-data",
    "protected": False,
    "default": False,
}
OLD = {**CHILD, "name": "pr-17-feature", "id": "br-old", "parent_id": "br-other"}


class Providers:
    def __init__(self):
        self.branches = [dict(PARENT), dict(OLD)]
        self.endpoint = {
            "id": "ep-preview",
            "host": HOST,
            "branch_id": "br-preview",
            "type": "read_write",
            "disabled": False,
        }
        self.environment = {
            "name": "portfolio-pr-17",
            "projectId": "railway",
            "sourceEnvironment": {"name": "preview-base"},
            "isEphemeral": True,
            "serviceInstances": {
                "edges": [
                    {
                        "node": {
                            "serviceId": "api",
                            "serviceName": "fastapi",
                            "latestDeployment": {"id": "deploy"},
                        }
                    }
                ]
            },
        }
        self.neon_writes = []
        self.railway_writes = []
        self.created = dict(CHILD)
        self.direct_host = HOST

    def neon(self, path, method="GET", body=None):
        if method != "GET":
            self.neon_writes.append((path, method, body))
        if method == "POST":
            assert path == "/branches"
            assert body["branch"]["parent_id"] == "br-dedicated"
            assert body["branch"]["name"] == NAME
            self.branches.append({**self.created, "expires_at": body["branch"]["expires_at"]})
            return {"branch": self.created}
        if method == "PATCH":
            assert path == "/branches/br-preview"
            self.branches[-1].update(body["branch"])
            return {}
        if method == "DELETE":
            assert path == "/branches/br-preview"
            self.branches.pop()
            return {}
        if path.startswith("/branches?"):
            return {"branches": self.branches}
        if path.endswith("/endpoints"):
            assert path == "/branches/br-preview/endpoints"
            return {"endpoints": [self.endpoint]}
        assert path.startswith("/connection_uri?")
        args = parse_qs(path.split("?")[1])
        assert args["branch_id"] == ["br-preview"]
        assert args["endpoint_id"] == ["ep-preview"]
        host = HOST.replace(".", "-pooler.", 1) if args["pooled"] == ["true"] else self.direct_host
        return {"uri": f"postgresql://neondb_owner:fake-canary@{host}/neondb?sslmode=require"}

    def railway(self, document, variables):
        if "environment(id:" in document:
            assert variables == {"id": "env-17"}
            return {"environment": self.environment}
        assert "variableCollectionUpsert" in document
        write = variables["input"]
        assert write["serviceId"] == "api" and write["projectId"] == "railway"
        assert write["environmentId"] == "env-17" and write["replace"] is False
        self.railway_writes.append(write)
        return {"variableCollectionUpsert": True}


@pytest.fixture
def providers(monkeypatch):
    for key, value in {
        "PR_NUMBER": "17",
        "PR_SHA": SHA,
        "PR_ACTION": "setup",
        "REFRESH_DEPLOYMENT": "false",
        "NEON_PROJECT_ID": "project",
        "PREVIEW_NEON_PARENT_ID": "br-dedicated",
        "NEON_API_KEY": "synthetic",
        "RAILWAY_ENV_ID": "env-17",
        "RAILWAY_PROJECT_ID": "railway",
        "RAILWAY_FASTAPI_SERVICE_ID": "api",
    }.items():
        monkeypatch.setenv(key, value)
    fake = Providers()
    monkeypatch.setattr(preview, "neon", fake.neon)
    monkeypatch.setattr(preview, "query", fake.railway)
    monkeypatch.setattr(preview.time, "sleep", lambda _: None)
    return fake


def test_open_retry_and_expiry(providers, capsys):
    providers.branches[0]["current_state"] = "archived"
    preview.main()
    ttl = datetime.fromisoformat(providers.branches[-1]["expires_at"])
    assert timedelta(days=13, hours=23) < ttl - datetime.now(UTC) <= timedelta(days=14)
    providers.branches[-1]["expires_at"] = "2000-01-01T00:00:00Z"
    preview.main()
    assert datetime.fromisoformat(providers.branches[-1]["expires_at"]) >= ttl
    providers.branches.pop()  # Neon already expired the child
    preview.main()
    assert [method for _, method, _ in providers.neon_writes] == ["POST", "PATCH", "POST"]
    assert providers.branches[1] == OLD
    for index, write in enumerate(providers.railway_writes):
        assert write["skipDeploys"]
        if index % 2 == 0:
            assert write["variables"] == dict.fromkeys(preview.KEYS, "")
        else:
            check_preview_database({**RUNTIME, **write["variables"]})
    assert "fake-canary" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "case", ["missing", "alias", "duplicate", "pending", "invalid", "other-project"]
)
def test_unavailable_parent_disables_old_binding(providers, case):
    parent = providers.branches[0]
    if case == "missing":
        providers.branches.pop(0)
    elif case == "alias":
        parent["name"] = "dev"
    elif case == "duplicate":
        providers.branches.append(dict(parent))
    elif case == "pending":
        parent["pending_state"] = "archived"
    elif case == "invalid":
        parent["current_state"] = "init"
    else:
        parent["project_id"] = "other"
    with pytest.raises(RuntimeError):
        preview.main()
    assert not providers.neon_writes
    assert len(providers.railway_writes) == 1
    assert not any(providers.railway_writes[0]["variables"].values())


@pytest.mark.parametrize("case", ["new", "reuse", "readback", "endpoint", "url", "ttl"])
def test_unverified_child_is_never_published(providers, case, monkeypatch):
    if case == "new":
        providers.created["parent_id"] = "br-other"
    elif case == "reuse":
        providers.branches.append({**CHILD, "parent_id": "br-other"})
    elif case in {"readback", "ttl"}:

        def neon(*args, **kwargs):
            result = providers.neon(*args, **kwargs)
            if "branch" in result:
                key = "parent_id" if case == "readback" else "expires_at"
                providers.branches[-1][key] = None
            return result

        monkeypatch.setattr(preview, "neon", neon)
    elif case == "endpoint":
        providers.endpoint["branch_id"] = "br-other"
    else:
        providers.direct_host = "ep-other.region.aws.neon.tech"
    with pytest.raises((RuntimeError, ValueError)) as error:
        preview.main()
    assert "fake-canary" not in str(error.value)
    if case == "reuse":
        assert not providers.neon_writes
    assert len(providers.railway_writes) == 1
    assert not any(providers.railway_writes[0]["variables"].values())


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "pr-171"},
        {"projectId": "other"},
        {"sourceEnvironment": None},
        {"sourceEnvironment": {"name": "development"}},
        {"isEphemeral": False},
        {"serviceInstances": {"edges": []}},
    ],
)
def test_target_checked_before_writes(providers, changes):
    providers.environment.update(changes)
    with pytest.raises(RuntimeError):
        preview.main()
    assert not providers.railway_writes and not providers.neon_writes


def test_railway_must_confirm_invalidation(providers, monkeypatch):
    monkeypatch.setattr(
        preview,
        "query",
        lambda doc, args: (
            providers.railway(doc, args)
            if "environment(id:" in doc
            else {"variableCollectionUpsert": False}
        ),
    )
    with pytest.raises(RuntimeError):
        preview.main()
    assert not providers.neon_writes


@pytest.mark.parametrize("active", [True, False])
def test_refresh_deploys_only_existing_service_after_binding(providers, monkeypatch, active):
    monkeypatch.setenv("REFRESH_DEPLOYMENT", "true")
    if not active:
        providers.environment["serviceInstances"]["edges"][0]["node"]["latestDeployment"] = None
    preview.main()
    assert [w["skipDeploys"] for w in providers.railway_writes] == [True, not active]


def test_close_is_scoped_and_idempotent(providers, monkeypatch):
    monkeypatch.setenv("PR_ACTION", "closed")
    providers.branches.append({**CHILD, "parent_id": "br-other"})
    with pytest.raises(RuntimeError):
        preview.main()
    providers.branches[-1] = dict(CHILD)
    preview.main()
    preview.main()
    assert providers.branches == [PARENT, OLD]
    assert providers.neon_writes == [("/branches/br-preview", "DELETE", None)]
    assert not providers.railway_writes


@pytest.mark.parametrize(
    "key,value",
    [
        ("PR_DATABASE_COMMIT", "b" * 40),
        ("RAILWAY_GIT_COMMIT_SHA", ""),
        ("INFORMATIONAL_NEON_BRANCH_NAME", "preview-pr-171"),
        ("PR_DATABASE_HOST", ""),
        ("DATABASE_URL_UNPOOLED", "invalid"),
        ("DATABASE_URL", "invalid"),
        ("RAILWAY_ENVIRONMENT_NAME", "pr-19-test"),
    ],
)
def test_preview_startup_rejects_stale_bindings(providers, key, value):
    preview.main()
    env = {**RUNTIME, **providers.railway_writes[-1]["variables"], key: value}
    with pytest.raises(ValueError):
        check_preview_database(env)
    for name in ("production", "development", "local", ""):
        check_preview_database({"RAILWAY_ENVIRONMENT_NAME": name})


@pytest.mark.parametrize("code", [423, 503, 500, None])
def test_neon_write_retries_only_safe_responses(monkeypatch, code):
    monkeypatch.setenv("NEON_PROJECT_ID", "test")
    monkeypatch.setenv("NEON_API_KEY", "synthetic")
    monkeypatch.setattr(preview.time, "sleep", lambda delay: None)
    error = HTTPError("url", code, "fake-canary", {}, None) if code else URLError("fake-canary")
    transport = MagicMock(side_effect=[error, io.BytesIO(json.dumps({"ok": True}).encode())])
    monkeypatch.setattr(preview.urllib.request, "urlopen", transport)
    if code in {423, 503}:
        assert preview.neon("/branches", "POST", {"branch": {}}) == {"ok": True}
        assert transport.call_count == 2
    else:
        with pytest.raises(RuntimeError) as failure:
            preview.neon("/branches", "POST", {"branch": {}})
        assert "fake-canary" not in str(failure.value)
        assert transport.call_count == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"id": "br-unexpected"},
        {"name": "development"},
        {"protected": False},
        {"parent_id": "br-development"},
        {"default": False},
    ],
)
def test_preview_root_must_be_the_protected_isolated_source(providers, fields):
    providers.branches[0].update(fields)
    with pytest.raises(RuntimeError):
        preview.main()
    assert not providers.neon_writes
    assert not any(providers.railway_writes[0]["variables"].values())
