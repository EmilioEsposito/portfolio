"""Trusted integration controller. No PR files are fetched by this process."""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener

import preview_database as db
from railway_pr_sleep import query
from request_integration import NAMESPACE, REPO, message

BRANCH = "integration"
ORIGIN = "https://react-router-integration.up.railway.app"


class NoRedirect(HTTPRedirectHandler):
    """Never follow a test server to a second host."""

    def redirect_request(self, *args, **kwargs):
        return None


def probe(url: str) -> dict:
    with build_opener(NoRedirect()).open(Request(url), timeout=20) as response:
        if response.url != url or response.status != 200:
            raise RuntimeError("Unexpected integration response")
        return json.loads(response.read(262145))


def revision() -> tuple[int, str]:
    number, sha = os.environ["PR_NUMBER"], os.environ["PR_SHA"]
    if not re.fullmatch("[1-9][0-9]*", number) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Invalid revision")
    return int(number), sha


def current() -> bool:
    number, sha = revision()
    current_pr = json.loads(
        subprocess.check_output(
            [
                "gh",
                "pr",
                "view",
                str(number),
                "--repo",
                REPO,
                "--json",
                "state,headRefOid,isCrossRepository,baseRefName,headRefName",
            ],
            text=True,
        )
    )
    return (
        current_pr["state"] == "OPEN"
        and not current_pr["isCrossRepository"]
        and current_pr["headRefOid"] == sha
        and current_pr["baseRefName"] == "main"
        and current_pr["headRefName"] != "dev"
    )


def authorize() -> None:
    number, sha = revision()
    issued = int(os.environ["ISSUED"])
    if not 0 <= time.time() - issued <= 600 or os.environ.get("GITHUB_RUN_ATTEMPT") != "1":
        raise RuntimeError("New authorization required")
    with tempfile.TemporaryDirectory() as tmp:
        sig = Path(tmp) / "request.sig"
        sig.write_bytes(base64.b64decode(os.environ["APPROVAL"], validate=True))
        keys = Path(tmp) / "allowed"
        keys.write_text(os.environ["APPROVERS"] + "\n")
        subprocess.run(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-n",
                NAMESPACE,
                "-f",
                str(keys),
                "-I",
                "portfolio",
                "-s",
                str(sig),
            ],
            input=message(number, sha, issued),
            capture_output=True,
            check=True,
        )
    if not current():
        raise RuntimeError("Pull request changed")


def services() -> dict[str, str]:
    env = query(
        """query($id:String!){environment(id:$id){
        projectId name isEphemeral deploymentTriggers{edges{node{id}}}
        serviceInstances{edges{node{serviceId serviceName cronSchedule}}}
    }}""",
        {"id": os.environ["RAILWAY_ENV_ID"]},
    )["environment"]
    items = [e["node"] for e in env["serviceInstances"]["edges"]]
    actual = {s["serviceName"]: s["serviceId"] for s in items}
    if (
        env["name"] != BRANCH
        or env["projectId"] != os.environ["RAILWAY_PROJECT_ID"]
        or env["isEphemeral"] is not False
        or env["deploymentTriggers"]["edges"]
        or len(items) != 2
        or any(s["cronSchedule"] for s in items)
        or set(actual) != {"react-router", "fastapi"}
        or actual["fastapi"] != os.environ["RAILWAY_FASTAPI_SERVICE_ID"]
    ):
        raise RuntimeError("Integration target does not match")
    return actual


def statefile() -> Path:
    return Path(os.environ["RUNNER_TEMP"]) / "integration-resources.json"


def deployment(dep_id: str, service_id: str) -> dict:
    result = query(
        """query($id:String!){deployment(id:$id){
      id status meta serviceId environmentId projectId
    }}""",
        {"id": dep_id},
    )["deployment"]
    if (
        result["projectId"] != os.environ["RAILWAY_PROJECT_ID"]
        or result["environmentId"] != os.environ["RAILWAY_ENV_ID"]
        or result["serviceId"] != service_id
        or result["id"] != dep_id
    ):
        raise RuntimeError("Unexpected deployment target")
    return result


def start() -> None:
    targets = services()
    _, existing = db.branches(BRANCH)
    if existing or not current():
        raise RuntimeError("Integration is busy or request is stale")
    _, sha = revision()
    child = db.provision(BRANCH, ttl_hours=2, create_only=True)
    state = {"branch": child["id"], "deployments": {}}
    statefile().write_text(json.dumps(state))
    db.upsert(db.binding(child, sha))
    for name, svc in targets.items():
        if not current():
            raise RuntimeError("Updated PR")
        print("Requesting reviewed deployment for", name, flush=True)
        dep = query(
            """mutation($id:String!,$service:String!,$sha:String!){
          serviceInstanceDeployV2(environmentId:$id,serviceId:$service,commitSha:$sha)
        }""",
            {"id": os.environ["RAILWAY_ENV_ID"], "service": svc, "sha": sha},
        )["serviceInstanceDeployV2"]
        if not dep:
            raise RuntimeError("No deployment id")
        state["deployments"][name] = dep
        statefile().write_text(json.dumps(state))
    for _ in range(60):
        if not current():
            raise RuntimeError("Updated PR")
        ready = True
        for name, dep in state["deployments"].items():
            live = deployment(dep, targets[name])
            status = live["status"]
            if status in {"FAILED", "CRASHED", "CANCELED", "REMOVED", "SKIPPED", "NEEDS_APPROVAL"}:
                raise RuntimeError("Deployment did not complete")
            if status != "SUCCESS":
                ready = False
            elif live["meta"].get("commitHash") != sha:
                raise RuntimeError("Commit mismatch")
        if ready:
            break
        time.sleep(10)
    else:
        raise RuntimeError("Deployment timed out")
    if not current() or probe(ORIGIN + "/api/health").get("status") != "healthy":
        raise RuntimeError("Unexpected integration health")
    if not probe(ORIGIN + "/api/showing-bookings/public/units/900-01").get("offers"):
        raise RuntimeError("Missing sample times")
    print(f"Ready: {ORIGIN}/showings/900-01")


def stop() -> None:
    if not statefile().exists():
        return
    state = json.loads(statefile().read_text())
    targets = services()
    errors = []
    for name, dep in state["deployments"].items():
        try:
            if deployment(dep, targets[name])["status"] not in {"REMOVED", "REMOVING"}:
                result = query("mutation($id:String!){deploymentRemove(id:$id)}", {"id": dep})
                if result["deploymentRemove"] is not True:
                    errors.append(name)
        except Exception:
            errors.append(name)
    _, child = db.branches(BRANCH)
    if child:
        if child["id"] != state["branch"]:
            raise RuntimeError("Integration database changed")
        db.upsert(dict.fromkeys(db.KEYS, ""))
        db.neon(f"/branches/{child['id']}", "DELETE")
    if errors:
        raise RuntimeError("Incomplete deployment cleanup")


def hold() -> None:
    for _ in range(30):
        if not current():
            return
        time.sleep(20)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = {"verify": authorize, "start": start, "hold": hold, "stop": stop}
    parser.add_argument("action", choices=actions)
    action = parser.parse_args().action
    try:
        actions[action]()
    except Exception as exc:
        # Never print a provider response or a connection string.
        sys.exit(
            f"Integration {action} failed ({type(exc).__name__}). Check the revision and service status."
        )
