"""Check a Railway preview before any engine, readiness probe or migration runs."""

import re
from collections.abc import Mapping
from urllib.parse import parse_qsl, urlsplit


def check_urls(host: str, pooled: str, direct: str) -> None:
    if not re.fullmatch(r"ep-[a-z0-9-]+(?:\.[a-z0-9-]+)+\.neon\.tech", host):
        raise ValueError("Missing or invalid preview endpoint")
    for url, expected in ((direct, host), (pooled, host.replace(".", "-pooler.", 1))):
        try:
            parts = urlsplit(url)
            valid = (
                parts.scheme in {"postgresql", "postgres"}
                and parts.hostname == expected
                and parts.port in {None, 5432}
                and parts.username == "neondb_owner"
                and parts.password
                and parts.path == "/neondb"
                and not parts.fragment
                and all(
                    key in {"sslmode", "channel_binding"}
                    for key, _ in parse_qsl(parts.query, keep_blank_values=True)
                )
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Database URL does not match the verified preview endpoint")


def check_preview_database(env: Mapping[str, str]) -> None:
    match = re.fullmatch(
        r"(?:portfolio-)?pr-([1-9][0-9]*)(?:-[\w-]+)?", env.get("RAILWAY_ENVIRONMENT_NAME", "")
    )
    if not match:
        return

    sha = env.get("RAILWAY_GIT_COMMIT_SHA", "")
    if (
        not re.fullmatch("[0-9a-f]{40}", sha)
        or sha != env.get("PR_DATABASE_COMMIT")
        or env.get("INFORMATIONAL_NEON_BRANCH_NAME") != f"preview-pr-{match[1]}"
    ):
        raise ValueError("Preview database setup has not completed for this PR commit")
    check_urls(
        env.get("PR_DATABASE_HOST", ""),
        env.get("DATABASE_URL", ""),
        env.get("DATABASE_URL_UNPOOLED", ""),
    )
