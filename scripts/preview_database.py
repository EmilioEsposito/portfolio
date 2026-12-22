"""Provision and bind one PR's short-lived Neon branch. No URLs leave this process."""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

from railway_pr_sleep import query

# The Actions runner uses only the standard library. Avoid importing the application package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api/src/database"))
from preview_binding import check_urls

PARENT = "preview-base"
KEYS = (
    "DATABASE_URL",
    "DATABASE_URL_UNPOOLED",
    "INFORMATIONAL_NEON_BRANCH_NAME",
    "PR_DATABASE_HOST",
    "PR_DATABASE_COMMIT",
)


def neon(path: str, method: str = "GET", body: dict | None = None) -> dict:
    request = urllib.request.Request(
        f"https://console.neon.tech/api/v2/projects/{os.environ['NEON_PROJECT_ID']}{path}",
        method=method,
        data=json.dumps(body).encode() if body else None,
        headers={
            "Authorization": f"Bearer {os.environ['NEON_API_KEY']}",
            "Content-Type": "application/json",
        },
    )
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            # Only replay writes for statuses Neon documents as safe to retry.
            exc.close()
            if method == "DELETE" and exc.code == 404:
                return {}
            if exc.code not in {423, 503} and not (
                method == "GET" and exc.code in {429, 500, 502, 504}
            ):
                raise RuntimeError(f"Neon {method} failed (HTTP {exc.code})") from None
        except (OSError, ValueError):
            if method != "GET":
                raise RuntimeError("Unconfirmed Neon write. Retry setup to reconcile.") from None
        if attempt < 4:
            time.sleep(2**attempt)
    raise RuntimeError("Neon retry budget exhausted")


def branches(name: str) -> tuple[dict, dict | None]:
    result = neon("/branches?limit=10000")
    if (result.get("pagination") or {}).get("next"):
        raise RuntimeError("Incomplete Neon branch list")
    parents = [b for b in result["branches"] if b["name"] == PARENT]
    children = [b for b in result["branches"] if b["name"] == name]
    if len(parents) != 1 or len(children) > 1:
        raise RuntimeError("Expected one preview root and at most one preview")
    parent = parents[0]
    if (
        parent["project_id"] != os.environ["NEON_PROJECT_ID"]
        or not parent["id"]
        or parent["id"] != os.environ.get("PREVIEW_NEON_PARENT_ID")
        or parent.get("parent_id") is not None
        or parent.get("default") is not True
        # Only protected Neon parents give each child independent passwords.
        or parent.get("protected") is not True
        or parent["current_state"] not in {"ready", "archived"}
        or parent.get("pending_state")
        or parent.get("expires_at")
    ):
        raise RuntimeError("Protected preview root unavailable")
    child = children[0] if children else None
    if child:
        verify(child, name, parent)
    return parent, child


def verify(child: dict, name: str, parent: dict) -> None:
    if (
        child["name"] != name
        or child["project_id"] != parent["project_id"]
        or not child["id"]
        or child["id"] == parent["id"]
        or child.get("parent_id") != parent["id"]
        or child.get("init_source") != "parent-data"
        or child["default"] is not False
        or child["protected"] is not False
    ):
        raise RuntimeError("Unexpected Neon preview branch or parent")


def provision(name: str, *, ttl_hours: int = 14 * 24, create_only: bool = False) -> dict:
    parent, child = branches(name)
    if create_only and child:
        raise RuntimeError("Refusing to reuse an integration database")
    expiry = (datetime.now(UTC) + timedelta(hours=ttl_hours)).replace(microsecond=0)
    ttl = {"expires_at": expiry.strftime("%Y-%m-%dT%H:%M:%SZ")}
    if child is None:
        child = neon(
            "/branches",
            "POST",
            {
                "branch": {
                    "name": name,
                    "parent_id": parent["id"],
                    "init_source": "parent-data",
                    **ttl,
                },
                "endpoints": [{"type": "read_write"}],
            },
        )["branch"]
        verify(child, name, parent)
    else:
        neon(f"/branches/{child['id']}", "PATCH", {"branch": ttl})

    # A successful create can still be initializing. Recheck both identities and
    # the recorded expiration, even when recovering a previous partial run.
    for attempt in range(12):
        current, live = branches(name)
        if current["id"] != parent["id"] or (live and live["id"] != child["id"]):
            raise RuntimeError("Neon branch changed during preview setup")
        if (
            live
            and live["current_state"] in {"ready", "archived"}
            and not live.get("pending_state")
            and live.get("expires_at")
            and datetime.fromisoformat(live["expires_at"]) == expiry
        ):
            return live
        if attempt < 11:
            time.sleep(5)
    raise RuntimeError("Neon preview did not become ready with the requested expiration")


def binding(child: dict, sha: str) -> dict[str, str]:
    endpoints = neon(f"/branches/{child['id']}/endpoints")["endpoints"]
    writers = [ep for ep in endpoints if ep["type"] == "read_write"]
    if len(writers) != 1 or writers[0]["branch_id"] != child["id"] or writers[0]["disabled"]:
        raise RuntimeError("Expected one writable Neon preview endpoint")
    writer = writers[0]

    def uri(pooled: bool) -> str:
        params = urlencode(
            {
                "branch_id": child["id"],
                "endpoint_id": writer["id"],
                "database_name": "neondb",
                "role_name": "neondb_owner",
                "pooled": str(pooled).lower(),
            }
        )
        return neon(f"/connection_uri?{params}")["uri"]

    pooled, direct = uri(True), uri(False)
    check_urls(writer["host"], pooled, direct)
    return {
        "DATABASE_URL": pooled,
        "DATABASE_URL_UNPOOLED": direct,
        "INFORMATIONAL_NEON_BRANCH_NAME": child["name"],
        "PR_DATABASE_HOST": writer["host"],
        "PR_DATABASE_COMMIT": sha,
    }


def preview_is_deployed(number: str) -> bool:
    environment = query(
        """query($id: String!) { environment(id: $id) {
          projectId name isEphemeral sourceEnvironment { id name } serviceInstances { edges { node {
            serviceId serviceName latestDeployment { id }
          } } }
        } }""",
        {"id": os.environ["RAILWAY_ENV_ID"]},
    )["environment"]
    services = [
        edge["node"]
        for edge in environment["serviceInstances"]["edges"]
        if edge["node"]["serviceId"] == os.environ["RAILWAY_FASTAPI_SERVICE_ID"]
    ]
    if (
        environment["projectId"] != os.environ["RAILWAY_PROJECT_ID"]
        or environment["isEphemeral"] is not True
        or (environment.get("sourceEnvironment") or {}).get("name") != PARENT
        or not re.fullmatch(rf"(?:portfolio-)?pr-{number}(?:-[\w-]+)?", environment["name"])
        or len(services) != 1
        or services[0]["serviceName"] != "fastapi"
    ):
        raise RuntimeError("Refusing to change an unrelated Railway service or environment")
    return services[0]["latestDeployment"] is not None


def upsert(values: dict[str, str], *, deploy: bool = False) -> None:
    result = query(
        """mutation($input: VariableCollectionUpsertInput!) {
          variableCollectionUpsert(input: $input)
        }""",
        {
            "input": {
                "projectId": os.environ["RAILWAY_PROJECT_ID"],
                "environmentId": os.environ["RAILWAY_ENV_ID"],
                "serviceId": os.environ["RAILWAY_FASTAPI_SERVICE_ID"],
                "variables": values,
                "replace": False,
                "skipDeploys": not deploy,
            }
        },
    )
    if result.get("variableCollectionUpsert") is not True:
        raise RuntimeError("Railway did not confirm the database update")


def main() -> None:
    number = os.environ["PR_NUMBER"]
    if not re.fullmatch("[1-9][0-9]*", number):
        raise RuntimeError("Invalid PR number")
    name = f"preview-pr-{number}"
    if os.environ["PR_ACTION"] == "closed":
        _, child = branches(name)
        if child:
            neon(f"/branches/{child['id']}", "DELETE")
        return

    sha = os.environ["PR_SHA"]
    if os.environ["PR_ACTION"] != "setup" or not re.fullmatch("[0-9a-f]{40}", sha):
        raise RuntimeError("Invalid PR commit")
    deployed = preview_is_deployed(number)
    # An older checkout may have no startup guard. Invalidate inherited or stale
    # settings before contacting Neon, without deploying an empty configuration.
    upsert(dict.fromkeys(KEYS, ""))
    values = binding(provision(name), sha)
    upsert(values, deploy=deployed and os.environ.get("REFRESH_DEPLOYMENT") == "true")
    print("Verified Neon preview and updated Railway database settings.")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        sys.exit(str(exc))
    except Exception:
        # Provider responses and malformed URLs may include sensitive inputs.
        sys.exit("Preview database operation failed. Check provider access and retry.")
