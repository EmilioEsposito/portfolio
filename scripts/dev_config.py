"""Service-scoped development configuration. Never write provider values to disk."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "73eb837a-ba86-4899-992c-cefd0c22b91f"
SERVICES = {"api": "fastapi", "web": "react-router"}
CLOUD_TOKEN = "PORTFOLIO_OP_SERVICE_ACCOUNT_TOKEN"
# An old binding by itself must still fail closed instead of selecting Railway.
# Never read its value or pass it to the reader.
CLOUD_SETTINGS = "PORTFOLIO_DEV_SETTINGS_JSON"
BASELINE = set(
    """PATH HOME LANG LC_ALL TERM SSL_CERT_FILE SSL_CERT_DIR REQUESTS_CA_BUNDLE
CURL_CA_BUNDLE NODE_EXTRA_CA_CERTS HTTPS_PROXY HTTP_PROXY ALL_PROXY NO_PROXY
https_proxy http_proxy all_proxy no_proxy XDG_DATA_HOME XDG_CACHE_HOME UV_CACHE_DIR
UV_PYTHON_INSTALL_DIR TMPDIR""".split()
)
API_ROUTING = {
    "SERNIA_TEAM_PHONE",
    "TWILIO_ESCALATION_FROM_NUMBER",
    "ESCALATION_IGNORED_SENDERS",
    "VAPID_CLAIM_EMAIL",
}
MCP_ROUTING = {
    "SERNIA_MCP_DEFAULT_USER",
    "QUO_SERNIA_AI_PHONE_ID",
    "QUO_SHARED_EXTERNAL_PHONE_ID",
    "QUO_INTERNAL_COMPANY",
    "CLICKUP_TEAM_ID",
    "INTERNAL_EMAIL_DOMAIN",
}
API_KEYS = API_ROUTING | set(
    """CLERK_SECRET_KEY CLICKUP_API_KEY
CRON_SECRET CLERK_WEBHOOK_SECRET GOOGLE_OAUTH_CLIENT_ID GOOGLE_OAUTH_CLIENT_SECRET
GOOGLE_SERVICE_ACCOUNT_CREDENTIALS OPENAI_API_KEY QUO_API_KEY_PORTFOLIO QUO_WEBHOOK_SECRET
PORTFOLIO_OPENROUTER_API_KEY SERNIA_ANTHROPIC_API_KEY
SESSION_SECRET_KEY TWILIO_ACCOUNT_SID TWILIO_AUTH_TOKEN VAPID_PRIVATE_KEY
VAPID_PUBLIC_KEY ESCALATION_CUSTOM_INSTRUCTIONS
GOOGLE_SHOWINGS_OAUTH_CLIENT_ID GOOGLE_SHOWINGS_OAUTH_CLIENT_SECRET
SHOWING_TOKEN_KEY TURNSTILE_SECRET_KEY TURNSTILE_SITE_KEY SERNIA_TEAM_PHONE_EXTENSION
SHOWING_PUBLIC_BASE_URL""".split()
)
WEB_KEYS = {
    "CLERK_SECRET_KEY",
    "VITE_CLERK_PUBLISHABLE_KEY",
    "CLERK_PUBLISHABLE_KEY",
}
MCP_KEYS = MCP_ROUTING | set(
    """FASTMCP_SERVER_AUTH_CLERK_DOMAIN FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID
FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET SERNIA_MCP_INTERNAL_BEARER_TOKEN
GOOGLE_SERVICE_ACCOUNT_CREDENTIALS QUO_API_KEY_PORTFOLIO CLICKUP_API_KEY""".split()
)
LOCAL_KEYS = set(
    """DATABASE_URL DATABASE_URL_UNPOOLED DATABASE_REQUIRE_SSL PORT VITE_PORT
BACKEND_PORT GOOGLE_OAUTH_REDIRECT_URI WORKSPACE_PATH BACKGROUND_AUTOMATION_ENABLED
AGENT_MESSAGING_ENVIRONMENT AGENT_MESSAGING_OWNER_ID AGENT_MESSAGING_KEY
AGENT_MESSAGING_ORIGIN AGENT_MESSAGING_PUBLIC_ORIGIN SERNIA_AI_LOCAL_MCP_TOOLS""".split()
)
# Optional operator-provided inputs for one-off local scripts and explicitly live
# tests. Never pass these to servers, web, MCP, or another repository in Cloud.
SCRIPT_INPUTS = {
    "TEST_DELEGATION_EMAIL",
    "TEST_QUO_CALL_THREAD_PHONE",
    "TEST_QUO_GROUP_THREAD_PHONES",
    "QUO_LIVE_GROUP_SMS_TEST",
    "TEST_INTERNAL_SMS_PHONE",
    "TEST_INTERNAL_SMS_PHONE_2",
    "SHOWING_TEST_EMAILS",
    "SHOWING_TEST_PHONES",
}
REQUIRED = {
    "api": set(
        """DATABASE_URL DATABASE_URL_UNPOOLED CLERK_SECRET_KEY SESSION_SECRET_KEY
GOOGLE_OAUTH_CLIENT_ID GOOGLE_OAUTH_CLIENT_SECRET GOOGLE_OAUTH_REDIRECT_URI
CLICKUP_API_KEY TWILIO_ACCOUNT_SID TWILIO_AUTH_TOKEN
SERNIA_TEAM_PHONE TWILIO_ESCALATION_FROM_NUMBER""".split()
    ),
    "web": {"CLERK_SECRET_KEY", "VITE_CLERK_PUBLISHABLE_KEY"},
    "mcp": {
        "FASTMCP_SERVER_AUTH_CLERK_DOMAIN",
        "FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID",
        "FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET",
        "SERNIA_MCP_BASE_URL",
    },
}


class ConfigError(Exception):
    """Messages contain only fixed diagnostics or known configuration names."""


def codex_cloud(host: dict[str, str]) -> bool:
    return bool(host.get("CODEX_ENVIRONMENT_ID")) or host.get("CODEX_CLOUD") == "1"


def claude_cloud(host: dict[str, str]) -> bool:
    return host.get("CLAUDE_CODE_REMOTE") == "true"


def cloud_session(host: dict[str, str]) -> bool:
    """An agent's own container, with its own checkout and database."""
    return codex_cloud(host) or claude_cloud(host)


def deployed(host: dict[str, str]) -> bool:
    return "RAILWAY_ENVIRONMENT_NAME" in host or any(
        k.startswith("RAILWAY_") and k.endswith("_ID") for k in host
    )


def uses_onepassword(root: Path, source: str, host: dict[str, str]) -> bool:
    """An explicit source wins. Only local checkouts consult the clone's shared Git config."""
    if source != "auto":
        return source == "1password"
    if cloud_session(host):
        # Keep unmigrated workspaces working. A partial setup must never fall back.
        return CLOUD_TOKEN in host or CLOUD_SETTINGS in host
    if CLOUD_TOKEN in host or CLOUD_SETTINGS in host:
        raise ConfigError("Cloud bindings need a Codex Cloud or Claude cloud session.")
    if deployed(host) or host.get("CI") in ("1", "true") or not (root / ".git").exists():
        return False
    result = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "config",
            "--local",
            "--no-includes",
            "--default",
            "auto",
            "--get",
            "portfolio.devConfigSource",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode or result.stdout.strip() not in {"auto", "1password"}:
        raise ConfigError("Check the clone's portfolio.devConfigSource Git setting.")
    return result.stdout.strip() == "1password"


def query(document: str, variables: dict[str, str], token: str) -> dict:
    # Send authorization through stdin, never argv, shell tracing, or a temp file.
    config = "\n".join(
        [
            'url = "https://backboard.railway.com/graphql/v2"',
            'request = "POST"',
            'header = "Content-Type: application/json"',
            "header = " + json.dumps("Authorization: Bearer " + token),
            "data = " + json.dumps(json.dumps({"query": document, "variables": variables})),
        ]
    )
    try:
        result = subprocess.run(
            ["curl", "--fail", "--silent", "--max-time", "30", "--config", "-"],
            input=config,
            text=True,
            capture_output=True,
            check=False,
        )
        payload = json.loads(result.stdout) if result.returncode == 0 else {}
        if payload.get("errors") or not isinstance(payload.get("data"), dict):
            raise ValueError
        return payload["data"]
    except (OSError, ValueError, TypeError, AttributeError):
        raise ConfigError(
            "Railway request failed; check token and network access (response suppressed)"
        ) from None


def fetch(service: str, host: dict[str, str]) -> dict[str, str]:
    token = host.get("RAILWAY_MCP_TOKEN")
    if not token:
        raise ConfigError("RAILWAY_MCP_TOKEN: missing")
    try:
        data = query(
            "query($id:String!) { project(id:$id) { environments { edges { node { id name } } } services { edges { node { id name } } } } }",
            {"id": PROJECT},
            token,
        )["project"]

        def exact(kind: str, name: str) -> str:
            ids = [
                edge["node"]["id"] for edge in data[kind]["edges"] if edge["node"]["name"] == name
            ]
            if len(ids) != 1:
                raise ConfigError("Exact Railway development service/environment not found")
            return ids[0]

        values = query(
            "query($project:String!,$environment:String!,$service:String!) { variables(projectId:$project,environmentId:$environment,serviceId:$service) }",
            {
                "project": PROJECT,
                "environment": exact("environments", "development"),
                "service": exact("services", SERVICES[service]),
            },
            token,
        )["variables"]
        if not isinstance(values, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in values.items()
        ):
            raise ValueError
        return values
    except (KeyError, TypeError, ValueError):
        raise ConfigError("Invalid Railway configuration response (response suppressed)") from None


def environment(
    service: str, values: dict[str, str], host: dict[str, str], source: str
) -> dict[str, str]:
    allowed = API_KEYS if service == "api" else WEB_KEYS
    if service == "api":
        # Operations get their own key: not the ambient SDK key.
        operations_key = values.get("PORTFOLIO_OPENROUTER_API_KEY", "").strip()
        if operations_key and operations_key in (
            values.get("OPENROUTER_API_KEY", "").strip(),
            host.get("OPENROUTER_API_KEY", "").strip(),
        ):
            raise ConfigError(
                "PORTFOLIO_OPENROUTER_API_KEY must be a separate development credential"
            )
    env = {k: v for k, v in host.items() if k in BASELINE}
    env.update({k: v for k, v in values.items() if k in allowed})
    # Only local input can select databases, ports, or enable automation. Hosted
    # Railway variables (including PATs and production webhook keys) never win.
    local = host if source == "railway" else {**values, **host}
    env.update({k: v for k, v in local.items() if k in LOCAL_KEYS})
    if service == "api":
        env.setdefault("PORT", "8000")
        env.setdefault(
            "GOOGLE_OAUTH_REDIRECT_URI", f"http://localhost:{env['PORT']}/api/oauth/callback"
        )
        env.setdefault("BACKGROUND_AUTOMATION_ENABLED", "false")
        env.setdefault("WORKSPACE_PATH", str(ROOT / ".local/workspace"))
    else:
        env.setdefault("VITE_PORT", "5173")
        env.setdefault("BACKEND_PORT", local.get("PORT", "8000"))
        # A frontend has no reason to receive local database settings.
        for key in LOCAL_KEYS - {"VITE_PORT", "BACKEND_PORT"}:
            env.pop(key, None)
    env.update(
        PORTFOLIO_CONFIG_SOURCE=source,
        PYTHON_DOTENV_DISABLED="1",
        LOGFIRE_SEND_TO_LOGFIRE="false",
        NODE_ENV="development",
    )
    return env


def resolve(
    service: str, source: str, host: dict[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    if source == "auto":
        source = "railway" if cloud_session(host) else "local"
    if source == "railway":
        values = fetch(service, host)
    else:
        # Unconfigured clones accept explicit process inputs only.
        allowed = API_KEYS if service == "api" else WEB_KEYS
        values = {k: v for k, v in host.items() if k in allowed}
    if (ROOT / ".git").is_file() and not (
        cloud_session(host) or deployed(host) or host.get("CI") in ("1", "true")
    ):
        if __package__:
            from scripts import worktree
        else:
            import worktree
        try:
            state = worktree.linked_settings(worktree.Checkout.find(ROOT))
        except worktree.WorktreeError as exc:
            raise ConfigError(str(exc)) from None
        if state:
            host = {**host, **worktree.routing(service, state)}
    return environment(service, values, host, source), values


def validate(service: str, env: dict[str, str]) -> list[str]:
    return sorted(
        key for key in REQUIRED[service] if not env.get(key) or env[key].strip("* =") == ""
    )


def validate_runtime(service: str, env: dict[str, str]) -> None:
    for key in ("VITE_PORT", "BACKEND_PORT") if service == "web" else ("PORT",):
        value = env.get(key, "")
        if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= 65535:
            raise ConfigError(f"{key}: invalid; supply an integer port from 1 to 65535")
    if service == "api" and env.get("BACKGROUND_AUTOMATION_ENABLED", "").lower() not in {
        "true",
        "false",
        "0",
        "1",
    }:
        raise ConfigError("BACKGROUND_AUTOMATION_ENABLED: invalid; use true, false, 1, or 0")
    if service == "api" and env["PORTFOLIO_CONFIG_SOURCE"] in {"railway", "1password"}:
        for key in ("DATABASE_URL", "DATABASE_URL_UNPOOLED"):
            if not env.get(key):
                continue  # names-only required-field report below
            try:
                url = urlsplit(env[key])
                safe = (
                    url.scheme in {"postgres", "postgresql"}
                    and url.hostname in {"localhost", "127.0.0.1", "::1"}
                    and not url.query
                    and not url.fragment
                    and bool(url.path.strip("/"))
                    and (url.port is None or 1 <= url.port <= 65535)
                )
            except ValueError:
                safe = False
            if not safe:
                raise ConfigError(f"{key}: supply a local PostgreSQL URL without query parameters")


def private_values(values: dict[str, str]) -> dict[str, str]:
    markers = (
        "SECRET",
        "TOKEN",
        "PASSWORD",
        "CREDENTIAL",
        "API_KEY",
        "PRIVATE_KEY",
        "AGENT_MESSAGING_KEY",
        "DATABASE_URL",
        "AUTH",
        "SALT",
        "_PAT",
    )
    return {
        k: v
        for k, v in values.items()
        if k in API_ROUTING
        or k in MCP_ROUTING
        or (not k.startswith("VITE_") and any(marker in k for marker in markers))
    }


def redact(line: str, values: dict[str, str]) -> str:
    # Include multiline credential parts; short nonempty values are redacted too.
    parts = {part for value in values.values() for part in (value, *value.splitlines()) if part}
    for part in sorted(parts, key=len, reverse=True):
        line = line.replace(part, "[redacted]")
    return line


def run(command: list[str], cwd: Path, env: dict[str, str], secrets: dict[str, str]) -> int:
    child = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )

    def stop(signum: int, _frame: object) -> None:
        try:
            os.killpg(child.pid, signum)
        except ProcessLookupError:
            pass

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        assert child.stdout is not None
        for line in child.stdout:
            print(redact(line, secrets), end="", flush=True)
        return child.wait()
    finally:
        if child.poll() is None:
            stop(signal.SIGTERM, None)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                stop(signal.SIGKILL, None)
                child.wait()
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def launch(
    service: str, action: str, env: dict[str, str], values: dict[str, str], *python_args: str
) -> int:
    """Validate, check or start an already resolved service configuration."""
    validate_runtime(service, env)
    if action == "check":
        print(f"{service} source: {env['PORTFOLIO_CONFIG_SOURCE']}", flush=True)
    missing = validate(service, env)
    for key in sorted(REQUIRED[service]):
        print(f"{service} {key}: {'missing' if key in missing else 'configured'}", flush=True)
    if service == "api":
        ready = bool(env.get("PORTFOLIO_OPENROUTER_API_KEY", "").strip("* ="))
        print(
            f"api PORTFOLIO_OPENROUTER_API_KEY: {'configured' if ready else 'missing (local inference disabled)'}",
            flush=True,
        )
    if missing:
        return 1
    if action == "check":
        return 0
    if action == "python":
        if service != "api" or not python_args:
            raise ConfigError("Supply API Python arguments after --.")
        if not (cloud_session(dict(os.environ)) or deployed(dict(os.environ))):
            env.update({key: os.environ[key] for key in SCRIPT_INPUTS if key in os.environ})
        command = [str(ROOT / ".venv/bin/python"), *python_args]
        cwd = ROOT
    elif action == "migrate":
        if service != "api":
            raise ConfigError("migrate requires api")
        command = [str(ROOT / ".venv/bin/python"), "-m", "alembic", "upgrade", "head"]
        cwd = ROOT
    elif service == "mcp":
        cwd = ROOT / "apps/sernia_mcp"
        command = [
            str(cwd / ".venv/bin/python"),
            "-m",
            "uvicorn",
            "sernia_mcp.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            env["PORT"],
            "--no-access-log",
        ]
    elif service == "api":
        command = [
            str(ROOT / ".venv/bin/python"),
            "-m",
            "uvicorn",
            "api.index:app",
            "--host",
            "127.0.0.1",
            "--port",
            env["PORT"],
            "--reload",
            # Uvicorn would log the OAuth callback code and state in the query.
            *(
                ["--no-access-log"]
                if env.get("AGENT_MESSAGING_ENVIRONMENT") or env.get("SERNIA_MCP_HOSTNAME")
                else []
            ),
        ]
        cwd = ROOT
    else:
        cwd = ROOT / "apps/web-react-router"
        if env["PORTFOLIO_CONFIG_SOURCE"] == "1password":
            # Skip the second pnpm startup and React Router's Node relaunch.
            env = {**env, "NODE_OPTIONS": "--conditions=development"}
            command = [
                "./node_modules/.bin/react-router",
                "dev",
                "--host",
                "127.0.0.1",
                "--strictPort",
            ]
        else:
            command = ["pnpm", "dev", "--host", "127.0.0.1"]
    private = private_values(
        {**values, **env, "RAILWAY_MCP_TOKEN": os.getenv("RAILWAY_MCP_TOKEN", "")}
    )
    private.update(
        {k: env[k] for k in SCRIPT_INPUTS if k in env and k != "QUO_LIVE_GROUP_SMS_TEST"}
    )
    return run(command, cwd, env, private)


def onepassword(service: str, action: str, host: dict[str, str], *python_args: str) -> int:
    """Pass only the selected reader's inputs to the locked SDK script."""
    if deployed(host) or (action == "migrate" and service != "api"):
        raise ConfigError("1Password startup requires local development or a cloud session.")
    command = [
        "uv",
        "run",
        "--no-config",
        "--locked",
        "--script",
        str(ROOT / "scripts/onepassword_dev.py"),
        service,
        action,
        *python_args,
    ]
    clean = {
        k: v
        for k, v in host.items()
        if k in BASELINE or k in {"VITE_PORT", "BACKEND_PORT", "PORT", "MCP_PORT"}
    }
    if service == "api" and not cloud_session(host):
        if action == "python":
            clean.update({k: host[k] for k in SCRIPT_INPUTS if k in host})
        if host.get("PORTFOLIO_EMBED_MCP") == "1":
            clean["PORTFOLIO_EMBED_MCP"] = "1"
        if host.get("SERNIA_AI_LOCAL_MCP_TOOLS"):
            clean["SERNIA_AI_LOCAL_MCP_TOOLS"] = host["SERNIA_AI_LOCAL_MCP_TOOLS"]
    if cloud_session(host):
        if not host.get(CLOUD_TOKEN, "").startswith("ops_"):
            raise ConfigError(f"Missing or invalid {CLOUD_TOKEN} in this cloud session.")
        # The reader gives a Claude session fewer keys, so that marker wins.
        marker = {"CLAUDE_CODE_REMOTE": "true"} if claude_cloud(host) else {"CODEX_CLOUD": "1"}
        clean.update(marker)
        clean[CLOUD_TOKEN] = host[CLOUD_TOKEN]
        if service == "api" and "PORTFOLIO_DATABASE_URL" in host:
            clean["PORTFOLIO_DATABASE_URL"] = host["PORTFOLIO_DATABASE_URL"]
    if action in {"start", "python"}:
        os.execvpe(command[0], command, clean)
    return subprocess.run(command, cwd=ROOT, env=clean, check=False).returncode


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", nargs="?", choices=[*SERVICES, "mcp", "all"], default="all")
    parser.add_argument(
        "action", nargs="?", choices=["start", "check", "migrate", "python"], default="check"
    )
    sources = ("auto", "local", "railway", "1password")
    parser.add_argument(
        "--source",
        choices=sources,
        default=os.getenv("DEV_CONFIG_SOURCE", "auto"),
    )
    argv = sys.argv[1:] if arguments is None else arguments
    split = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:split])
    python_args = argv[split + 1 :]
    if args.action == "python" and (args.service != "api" or not python_args):
        parser.error("use api python -- <Python arguments>")
    if args.action != "python" and python_args:
        parser.error("extra arguments require api python")
    if args.source not in sources:
        print("Unknown DEV_CONFIG_SOURCE.", file=sys.stderr)
        return 1
    if args.service == "all":
        if args.action != "check":
            parser.error("select api or web to start/migrate")
        return max(main([service, "check", "--source", args.source]) for service in SERVICES)
    try:
        host = dict(os.environ)
        if args.service == "web" and "PORTFOLIO_WEB_CONFIG_SOURCE" in host:
            if host["PORTFOLIO_WEB_CONFIG_SOURCE"] != "1password" or args.source == "railway":
                raise ConfigError("Invalid or conflicting web configuration source.")
            args.source = "1password"
        if uses_onepassword(ROOT, args.source, host):
            return onepassword(args.service, args.action, host, *python_args)
        if args.service == "mcp":
            raise ConfigError("Use --source 1password or the standalone MCP development commands.")
        env, values = resolve(args.service, args.source, host)
        return launch(args.service, args.action, env, values, *python_args)
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except OSError:
        print("Startup failed; verify installed Python, uv, pnpm, and curl tools", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
