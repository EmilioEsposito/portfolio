#!/usr/bin/env python3
"""Sign one short-lived Portfolio integration request from a trusted checkout."""

import argparse
import base64
import json
import os
import subprocess
import time
from pathlib import Path

REPO = "EmilioEsposito/portfolio"
NAMESPACE = "portfolio-integration-v1"


def message(number: int, sha: str, issued: int) -> bytes:
    return f"{REPO} integration {number} {sha} {issued}\n".encode("ascii")


def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args, "--repo", REPO], text=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", type=int)
    parser.add_argument("--sha", required=True, help="Full reviewed head commit")
    args = parser.parse_args()
    head = json.loads(
        gh(
            "pr",
            "view",
            str(args.number),
            "--json",
            "state,headRefOid,isCrossRepository,baseRefName,headRefName",
        )
    )
    if (
        head["state"] != "OPEN"
        or head["isCrossRepository"]
        or head["baseRefName"] != "main"
        or head["headRefName"] == "dev"
        or args.sha != head["headRefOid"]
    ):
        parser.error("Expected an open Portfolio PR to main at the approved revision.")
    key = Path(
        os.environ.get("PORTFOLIO_INTEGRATION_SIGNING_KEY", "~/.ssh/portfolio_integration")
    ).expanduser()
    issued = int(time.time())
    signature = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-n", NAMESPACE, "-f", str(key)],
        input=message(args.number, args.sha, issued),
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    print(
        gh(
            "workflow",
            "run",
            "integration-preview.yml",
            "--ref",
            "main",
            "-f",
            f"pr={args.number}",
            "-f",
            f"sha={args.sha}",
            "-f",
            f"issued={issued}",
            "-f",
            "signature=" + base64.b64encode(signature).decode("ascii"),
        ).strip()
    )


if __name__ == "__main__":
    main()
