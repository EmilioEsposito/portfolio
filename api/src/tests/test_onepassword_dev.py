"""The shared development reader must never need real Keychain or network access here."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import dev_config, worktree
from scripts import onepassword_dev as reader

PAIR = {"CLERK_SECRET_KEY": "sk_test_example", "VITE_CLERK_PUBLISHABLE_KEY": "pk_test_example"}


@pytest.fixture(autouse=True)
def isolated_reader(monkeypatch):
    # Never select real credentials or a host-specific execution path in unit tests.
    monkeypatch.setattr(reader.os, "environ", {})


def fake_client(names, values):
    return SimpleNamespace(
        environments=SimpleNamespace(
            list=AsyncMock(return_value=[SimpleNamespace(id="synthetic", name=n) for n in names]),
            list_secrets=AsyncMock(
                return_value=[SimpleNamespace(name=k, value=v) for k, v in values.items()]
            ),
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [[], ["wrong"], [reader.WEB, "extra"], [reader.WEB] * 2])
async def test_unexpected_grants_never_read_secrets(names):
    client = fake_client(names, PAIR)
    with pytest.raises(reader.ConfigError):
        await reader.read_settings(client, "web")
    client.environments.list_secrets.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"VITE_PORT": "8080"},
        {"BACKGROUND_AUTOMATION_ENABLED": "true"},
        {"DATABASE_URL": "wrong"},
        {"CLERK_SECRET_KEY": "sk_live_example"},
        {"VITE_CLERK_PUBLISHABLE_KEY": "pk_live_example"},
        {"CLERK_SECRET_KEY": ""},
        {"VITE_CLERK_PUBLISHABLE_KEY": None},
    ],
)
async def test_invalid_or_missing_credentials_and_reserved_names_fail(change):
    values = {k: v for k, v in (PAIR | change).items() if v is not None}
    with pytest.raises(reader.ConfigError) as error:
        await reader.read_settings(fake_client([reader.WEB], values), "web")
    assert "example" not in str(error.value)


@pytest.mark.asyncio
async def test_discover_once_and_read_exact_id():
    client = fake_client([reader.WEB], PAIR)
    assert await reader.read_settings(client, "web") == PAIR
    client.environments.list.assert_awaited_once()
    client.environments.list_secrets.assert_awaited_once_with("synthetic", reveal=True)


@pytest.mark.parametrize(
    "marker",
    ["CODEX_ENVIRONMENT_ID", "CODEX_CLOUD", "CLAUDE_CODE_REMOTE", "RAILWAY_ENVIRONMENT_ID"],
)
def test_cloud_cannot_request_local_keychain(marker, monkeypatch):
    monkeypatch.setenv(marker, "1" if marker == "CODEX_CLOUD" else "true")
    monkeypatch.setenv("PORTFOLIO_WEB_CONFIG_SOURCE", "1password")
    monkeypatch.setattr(dev_config.subprocess, "run", Mock(side_effect=AssertionError))
    assert dev_config.main(["web", "check"]) == 1


def test_mixed_check_does_not_give_bootstrap_credentials_to_uv(monkeypatch, tmp_path):
    monkeypatch.setattr(dev_config, "ROOT", tmp_path)
    monkeypatch.setattr(
        dev_config.os,
        "environ",
        {
            "PATH": "/fake",
            "PORTFOLIO_WEB_CONFIG_SOURCE": "1password",
            "OP_SERVICE_ACCOUNT_TOKEN": "never",
            "CLERK_SECRET_KEY": "stale",
            "RAILWAY_MCP_TOKEN": "never",
        },
    )
    resolve = Mock(
        return_value=(
            {k: "dummy" for k in dev_config.REQUIRED["api"]}
            | {
                "PORT": "8000",
                "PORTFOLIO_CONFIG_SOURCE": "local",
                "BACKGROUND_AUTOMATION_ENABLED": "false",
            },
            {},
        )
    )
    monkeypatch.setattr(dev_config, "resolve", resolve)
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(dev_config.subprocess, "run", run)
    assert dev_config.main([]) == 0
    resolve.assert_called_once()
    assert resolve.call_args.args[:2] == ("api", "auto")
    run.assert_called_once()
    assert run.call_args.kwargs["env"] == {"PATH": "/fake"}


def test_web_opt_in_preserves_api_oauth_log_protection(monkeypatch, tmp_path):
    monkeypatch.setattr(dev_config, "ROOT", tmp_path)
    monkeypatch.setattr(
        dev_config.os,
        "environ",
        {
            "PORTFOLIO_WEB_CONFIG_SOURCE": "1password",
            "AGENT_MESSAGING_ENVIRONMENT": "local",
            **dict.fromkeys(dev_config.REQUIRED["api"], "configured"),
        },
    )
    run = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "run", run)
    monkeypatch.setattr(dev_config, "onepassword", Mock(side_effect=AssertionError))
    assert dev_config.main(["api", "start"]) == 0
    command, _, child, _ = run.call_args.args
    assert "uvicorn" in command and "--no-access-log" in command
    assert child["PORTFOLIO_CONFIG_SOURCE"] == "local"
    assert "PORTFOLIO_WEB_CONFIG_SOURCE" not in child


def configure_pilot(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["onepassword_dev.py", "web", "check"])
    monkeypatch.setattr(
        worktree.Checkout,
        "find",
        lambda _: SimpleNamespace(git_dir="linked", common="main", main=Path("/unused")),
    )
    monkeypatch.setattr(worktree, "read_state", lambda _: {"web_port": 5203, "api_port": 8030})
    monkeypatch.setenv("VITE_PORT", "1234")
    monkeypatch.setenv("BACKEND_PORT", "9876")
    monkeypatch.setenv("CLERK_SECRET_KEY", "ambient-secret")
    monkeypatch.setenv("DATABASE_URL", "remote")
    monkeypatch.setenv("OP_SERVICE_ACCOUNT_TOKEN", "management")
    monkeypatch.setattr(dev_config, "resolve", Mock(side_effect=AssertionError("no fallback")))


def test_pilot_uses_checked_out_ports_and_only_web_secrets(monkeypatch):
    configure_pilot(monkeypatch)
    launcher = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "launch", launcher)
    monkeypatch.setattr(reader, "fetch", AsyncMock(return_value=PAIR))
    assert reader.main() == 0
    env = launcher.call_args.args[2]
    assert env["VITE_PORT"] == "5203" and env["BACKEND_PORT"] == "8030"
    assert env["CLERK_SECRET_KEY"] == PAIR["CLERK_SECRET_KEY"]
    assert env["PYTHON_DOTENV_DISABLED"] == "1"
    assert not {"OP_SERVICE_ACCOUNT_TOKEN", "DATABASE_URL", "RAILWAY_MCP_TOKEN"} & env.keys()


def test_primary_checkout_keeps_explicit_port_overrides(monkeypatch):
    configure_pilot(monkeypatch)
    monkeypatch.setattr(
        worktree.Checkout,
        "find",
        lambda _: SimpleNamespace(git_dir="main", common="main", main=Path("/unused")),
    )
    monkeypatch.setattr(reader, "fetch", AsyncMock(return_value=PAIR))
    launch = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "launch", launch)
    assert reader.main() == 0
    env = launch.call_args.args[2]
    assert env["VITE_PORT"] == "1234" and env["BACKEND_PORT"] == "9876"
    assert "DATABASE_URL" not in env


def test_start_replaces_launcher_with_locked_script(monkeypatch):
    host = {
        "PORTFOLIO_WEB_CONFIG_SOURCE": "1password",
        "PORTFOLIO_OPENROUTER_API_KEY": "private",
        "VITE_PORT": "5500",
        "BACKEND_PORT": "8100",
        "OP_SERVICE_ACCOUNT_TOKEN": "private",
    }
    replace = Mock(side_effect=SystemExit)
    monkeypatch.setattr(dev_config.os, "execvpe", replace)
    with pytest.raises(SystemExit):
        dev_config.onepassword("web", "start", host)
    executable, command, env = replace.call_args.args
    assert executable == "uv" and "--locked" in command and "--script" in command
    assert command[-1] == "start"
    assert env == {"VITE_PORT": "5500", "BACKEND_PORT": "8100"}


@pytest.mark.parametrize(
    "error",
    [TimeoutError("raw-secret"), RuntimeError("rate limit raw-secret"), OSError("raw-secret")],
)
def test_failure_suppresses_details_and_stops_without_fallback(error, monkeypatch, capsys):
    configure_pilot(monkeypatch)
    monkeypatch.setattr(reader, "fetch", AsyncMock(side_effect=error))
    launch = Mock()
    monkeypatch.setattr(dev_config, "launch", launch)
    assert reader.main() == 1
    launch.assert_not_called()
    assert "raw-secret" not in str(capsys.readouterr())


@pytest.mark.parametrize("secret", ["wrong", "", "ops_synthetic"])
def test_token_is_read_only_from_matching_keychain_item(monkeypatch, secret):
    monkeypatch.setattr(reader.sys, "platform", "darwin")
    monkeypatch.setenv("OP_SERVICE_ACCOUNT_TOKEN", "ops_unrelated")
    run = Mock(return_value=SimpleNamespace(stdout=secret + "\n"))
    monkeypatch.setattr(reader.subprocess, "run", run)
    if secret.startswith("ops_"):
        assert reader.service_token(reader.WEB) == secret
    else:
        with pytest.raises(reader.ConfigError):
            reader.service_token(reader.WEB)
    assert run.call_args.args[0] == [
        "/usr/bin/security",
        "find-generic-password",
        "-s",
        reader.WEB,
        "-a",
        reader.KEYCHAIN_ACCOUNT,
        "-w",
    ]
    assert run.call_args.kwargs["stdout"] == reader.subprocess.PIPE
    assert run.call_args.kwargs["stderr"] == reader.subprocess.DEVNULL


def test_web_pilot_pins_port_and_starts_router_without_relaunch(monkeypatch):
    run = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "run", run)
    for source in ("1password", "local"):
        env = dev_config.environment("web", PAIR, {}, source)
        assert dev_config.launch("web", "start", env, PAIR) == 0
        command, cwd, child, _ = run.call_args.args
        assert cwd == dev_config.ROOT / "apps/web-react-router"
        assert "NODE_OPTIONS" not in env
        if source == "1password":
            assert command[:2] == ["./node_modules/.bin/react-router", "dev"]
            assert "--strictPort" in command
            assert child["NODE_OPTIONS"] == "--conditions=development"
        else:
            assert command == ["pnpm", "dev", "--host", "127.0.0.1"]
            assert "NODE_OPTIONS" not in child


def test_neither_reader_failure_nor_explicit_local_mode_reads_old_files(monkeypatch, tmp_path):
    web = tmp_path / "apps/web-react-router"
    web.mkdir(parents=True)
    (web / ".env").write_text("CLERK_SECRET_KEY=legacy\nVITE_CLERK_PUBLISHABLE_KEY=public\n")
    monkeypatch.setattr(dev_config, "ROOT", tmp_path)
    monkeypatch.setattr(dev_config.os, "environ", {"PORTFOLIO_WEB_CONFIG_SOURCE": "1password"})
    run = Mock(return_value=SimpleNamespace(returncode=1))
    monkeypatch.setattr(dev_config.subprocess, "run", run)
    assert dev_config.main(["web", "check"]) == 1
    assert dev_config.main(["web", "check", "--source", "railway"]) == 1
    del dev_config.os.environ["PORTFOLIO_WEB_CONFIG_SOURCE"]
    assert dev_config.main(["web", "check"]) == 1
    dev_config.os.environ.update(PAIR)
    assert dev_config.main(["web", "check"]) == 0
    run.assert_called_once()


API_ROUTES = {
    "SERNIA_TEAM_PHONE": "+14125550123",
    "TWILIO_ESCALATION_FROM_NUMBER": "+14125550124",
    "ESCALATION_IGNORED_SENDERS": "+14125550125",
    "VAPID_CLAIM_EMAIL": "alerts@example.test",
}
MCP_ROUTES = {
    "SERNIA_MCP_DEFAULT_USER": "test@example.test",
    "QUO_SERNIA_AI_PHONE_ID": "test-ai-line",
    "QUO_SHARED_EXTERNAL_PHONE_ID": "test-line",
    "QUO_INTERNAL_COMPANY": "example-company",
    "CLICKUP_TEAM_ID": "test-team",
    "INTERNAL_EMAIL_DOMAIN": "example.test",
}
BACKEND_PAIR = {
    **API_ROUTES,
    **MCP_ROUTES,
    "CLERK_SECRET_KEY": "sk_test_api",
    "SESSION_SECRET_KEY": "session",
    "PORTFOLIO_OPENROUTER_API_KEY": "local-inference",
    "CLICKUP_API_KEY": "shared-client",
    "FASTMCP_SERVER_AUTH_CLERK_DOMAIN": "example.clerk.accounts.dev",
    "FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID": "client",
    "FASTMCP_SERVER_AUTH_CLERK_CLIENT_SECRET": "client-secret",
    "SERNIA_MCP_INTERNAL_BEARER_TOKEN": "internal",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("service", ["api", "web", "mcp"])
async def test_wrong_reader_never_reads_settings(service):
    other = reader.BACKEND if service == "web" else reader.WEB
    client = fake_client([other], BACKEND_PAIR)
    with pytest.raises(reader.ConfigError):
        await reader.read_settings(client, service)
    client.environments.list_secrets.assert_not_awaited()


@pytest.mark.asyncio
async def test_backend_service_filters_do_not_expose_sibling_credentials():
    api = await reader.read_settings(fake_client([reader.BACKEND], BACKEND_PAIR), "api")
    mcp = await reader.read_settings(fake_client([reader.BACKEND], BACKEND_PAIR), "mcp")
    assert set(api) == {
        *API_ROUTES,
        "CLERK_SECRET_KEY",
        "SESSION_SECRET_KEY",
        "PORTFOLIO_OPENROUTER_API_KEY",
        "CLICKUP_API_KEY",
    }
    assert set(mcp) == set(BACKEND_PAIR) - set(api) | {"CLICKUP_API_KEY"}
    assert MCP_ROUTES.items() <= mcp.items()
    assert (API_ROUTES | MCP_ROUTES).items() <= dev_config.private_values(BACKEND_PAIR).items()
    assert "SERNIA_MCP_INTERNAL_BEARER_TOKEN" not in api
    assert "SESSION_SECRET_KEY" not in mcp


@pytest.mark.parametrize(
    "bad_key",
    [
        "OP_SERVICE_ACCOUNT_TOKEN",
        "SERNIA_MCP_DISABLE_AUTH",
        "GITHUB_EMILIO_PERSONAL_WRITE_PAT",
        "RAILWAY_PROJECT_ID",
        "PORT",
        "DATABASE_URL",
        "AGENT_MESSAGING_ORIGIN",
        "BACKGROUND_AUTOMATION_ENABLED",
    ],
)
@pytest.mark.asyncio
async def test_backend_environment_cannot_set_deployment_or_safety_overrides(bad_key):
    client = fake_client([reader.BACKEND], BACKEND_PAIR | {bad_key: "untrusted"})
    with pytest.raises(reader.ConfigError):
        await reader.read_settings(client, "api")


def test_local_settings_cannot_supply_credentials(tmp_path):
    d = tmp_path / ".local"
    d.mkdir()
    path = d / "dev-settings.json"
    path.write_text(json.dumps({"api": {"CLICKUP_API_KEY": "untrusted"}}))
    with pytest.raises(reader.ConfigError) as error:
        reader.local_api_settings(tmp_path)
    assert "untrusted" not in str(error.value)


@pytest.mark.parametrize("service", ["api", "web", "mcp"])
def test_checkout_owns_ports_and_auth_policy(monkeypatch, tmp_path, service):
    configure_pilot(monkeypatch)
    (tmp_path / ".local").mkdir()
    (tmp_path / ".local/dev-settings.json").write_text(
        json.dumps(
            {
                "api": {"SERNIA_TEAM_PHONE": "stale", "AGENT_MESSAGING_ENVIRONMENT": "local"},
                "mcp": {"CLICKUP_TEAM_ID": "stale", "CLICKUP_API_KEY": "untrusted"},
            }
        )
    )
    monkeypatch.setattr(sys, "argv", ["onepassword_dev.py", service, "check"])
    checkout = SimpleNamespace(git_dir="linked", common="main", main=tmp_path, root=tmp_path)
    monkeypatch.setattr(worktree.Checkout, "find", lambda _: checkout)
    monkeypatch.setattr(
        worktree,
        "read_state",
        lambda _: {"web_port": 5203, "api_port": 8030, "database": "isolated"},
    )
    monkeypatch.setenv("MCP_PORT", "19009")
    monkeypatch.setenv("SERNIA_MCP_DISABLE_AUTH", "true")
    monkeypatch.setenv("GITHUB_EMILIO_PERSONAL_WRITE_PAT", "private")
    monkeypatch.setenv("BACKGROUND_AUTOMATION_ENABLED", "true")
    dummy = (
        {k: v for k, v in BACKEND_PAIR.items() if k in reader.SECRETS[service]}
        if service != "web"
        else PAIR
    )
    monkeypatch.setattr(reader, "fetch", AsyncMock(return_value=dummy))
    launch = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "launch", launch)
    assert reader.main() == 0
    env = launch.call_args.args[2]
    assert (
        not {
            "SERNIA_MCP_DISABLE_AUTH",
            "GITHUB_EMILIO_PERSONAL_WRITE_PAT",
            "OP_SERVICE_ACCOUNT_TOKEN",
        }
        & env.keys()
    )
    assert env["PYTHON_DOTENV_DISABLED"] == "1"
    if service == "api":
        assert API_ROUTES.items() <= env.items()
        assert "CLICKUP_TEAM_ID" not in env
        assert env["AGENT_MESSAGING_ENVIRONMENT"] == "local"
        assert env["PORT"] == "8030" and env["BACKGROUND_AUTOMATION_ENABLED"] == "false"
        assert (
            env["DATABASE_URL"] == env["DATABASE_URL_UNPOOLED"] == worktree.LOCAL_URL + "isolated"
        )
        assert env["GOOGLE_OAUTH_REDIRECT_URI"] == "http://localhost:8030/api/oauth/callback"
    else:
        assert "DATABASE_URL" not in env and "BACKGROUND_AUTOMATION_ENABLED" not in env
        if service == "mcp":
            assert MCP_ROUTES.items() <= env.items()
            assert env["CLICKUP_API_KEY"] == "shared-client"
            assert "SERNIA_TEAM_PHONE" not in env
            assert env["SERNIA_MCP_BASE_URL"] == "http://localhost:19009"
            assert env["PORT"] == "19009"
        else:
            assert not (API_ROUTES | MCP_ROUTES).keys() & env.keys()
            assert env["VITE_PORT"] == "5203" and env["BACKEND_PORT"] == "8030"


def test_invalid_source_cannot_fall_back_to_dotenv(monkeypatch):
    monkeypatch.setenv("DEV_CONFIG_SOURCE", "1passwrod")
    monkeypatch.setattr(dev_config, "resolve", Mock(side_effect=AssertionError))
    assert dev_config.main(["api", "check"]) == 1


@pytest.mark.parametrize("service", ["api", "mcp", "web"])
def test_share_locked_launcher_but_not_host_credentials(monkeypatch, service):
    monkeypatch.setattr(
        dev_config.os,
        "environ",
        {
            "DEV_CONFIG_SOURCE": "1password",
            "PATH": "/usr/bin",
            "OP_SERVICE_ACCOUNT_TOKEN": "private",
            "SERNIA_MCP_INTERNAL_BEARER_TOKEN": "private",
            "DATABASE_URL": "not-local",
            "CLERK_SECRET_KEY": "stale",
            "SERNIA_AI_LOCAL_MCP_TOOLS": "rental_listings_read",
        },
    )
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(dev_config.subprocess, "run", run)
    assert dev_config.main([service, "check"]) == 0
    command = run.call_args.args[0]
    assert command[-3:] == [str(dev_config.ROOT / "scripts/onepassword_dev.py"), service, "check"]
    expected = {"PATH": "/usr/bin"}
    if service == "api":
        expected["SERNIA_AI_LOCAL_MCP_TOOLS"] = "rental_listings_read"
    assert run.call_args.kwargs["env"] == expected


@pytest.mark.parametrize("service", ["web", "api", "mcp"])
def test_saved_source_is_used_without_environment_variables(monkeypatch, tmp_path, service):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(dev_config, "ROOT", tmp_path)
    monkeypatch.setattr(dev_config.os, "environ", {})
    git = Mock(return_value=SimpleNamespace(returncode=0, stdout="1password\n"))
    monkeypatch.setattr(dev_config.subprocess, "run", git)
    monkeypatch.setattr(dev_config, "resolve", Mock(side_effect=AssertionError("no fallback")))
    reader = Mock(return_value=1)
    monkeypatch.setattr(dev_config, "onepassword", reader)
    assert dev_config.main([service, "check"]) == 1
    reader.assert_called_once_with(service, "check", {})
    assert "--local" in git.call_args.args[0]


@pytest.mark.parametrize(
    "host",
    [
        {"CODEX_ENVIRONMENT_ID": "cloud"},
        {"CODEX_CLOUD": "1"},
        {"CLAUDE_CODE_REMOTE": "true"},
        {"RAILWAY_SERVICE_ID": "hosted"},
        {"CI": "true"},
    ],
)
def test_nonlocal_launch_skips_repository_preference(monkeypatch, tmp_path, host):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(dev_config.subprocess, "run", Mock(side_effect=AssertionError))
    assert not dev_config.uses_onepassword(tmp_path, "auto", host)


def test_script_inputs_are_local_only_and_redacted(monkeypatch):
    operator = {
        "TEST_DELEGATION_EMAIL": "test@example.test",
        "TEST_INTERNAL_SMS_PHONE": "+14125550123",
    }
    run = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "run", run)
    monkeypatch.setattr(dev_config.os, "environ", dict(operator))
    values = dict.fromkeys(dev_config.REQUIRED["api"], "synthetic")
    for action in ("python", "start"):
        env = dev_config.environment("api", values, operator, "local")
        args = ["-m", "scripts.check_google_credentials"] if action == "python" else []
        assert dev_config.launch("api", action, env, values, *args) == 0
        _, _, child, hidden = run.call_args.args
        if action == "python":
            assert operator.items() <= child.items()
            assert operator.items() <= hidden.items()
        else:
            assert not (operator.keys() & child.keys())

    handoff = Mock(side_effect=SystemExit)
    monkeypatch.setattr(dev_config.os, "execvpe", handoff)
    for cloud in (True, False):
        host = {**operator, dev_config.CLOUD_TOKEN: "ops_synthetic"}
        if cloud:
            host["CODEX_CLOUD"] = "1"
        with pytest.raises(SystemExit):
            dev_config.onepassword("api", "python", host, "-m", "scripts.check_google_credentials")
        child = handoff.call_args.args[2]
        assert (operator.items() <= child.items()) is not cloud
        if cloud:
            assert not (operator.keys() & child.keys())


def test_python_runner_passes_module_arguments_after_separator(monkeypatch):
    handoff = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "onepassword", handoff)
    monkeypatch.setattr(dev_config.os, "environ", {"DEV_CONFIG_SOURCE": "1password"})
    args = ["-m", "scripts.eval_escalation_context", "--output", "private path"]
    assert dev_config.main(["api", "python", "--", *args]) == 0
    handoff.assert_called_once_with("api", "python", dict(dev_config.os.environ), *args)


def test_python_runner_uses_api_virtualenv_and_filtered_settings(monkeypatch):
    run = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "run", run)
    values = dict.fromkeys(dev_config.REQUIRED["api"], "configured")
    env = dev_config.environment("api", values, {"OP_SERVICE_ACCOUNT_TOKEN": "private"}, "local")
    assert dev_config.launch("api", "python", env, values, "-m", "example", "--help") == 0
    cmd, cwd, child, _ = run.call_args.args
    assert cmd == [str(dev_config.ROOT / ".venv/bin/python"), "-m", "example", "--help"]
    assert cwd == dev_config.ROOT and child["PYTHON_DOTENV_DISABLED"] == "1"
    assert "OP_SERVICE_ACCOUNT_TOKEN" not in child


@pytest.mark.parametrize("marker", [{"CODEX_CLOUD": "1"}, {"CODEX_ENVIRONMENT_ID": "task"}])
@pytest.mark.parametrize("service", ["web", "api", "mcp"])
def test_cloud_passes_only_portfolio_inputs_to_reader(monkeypatch, service, marker):
    host = {
        **marker,
        "PATH": "/bin",
        dev_config.CLOUD_TOKEN: "ops_portfolio",
        dev_config.CLOUD_SETTINGS: "stale private settings",
        "PORTFOLIO_DATABASE_URL": "postgresql://localhost/portfolio",
        "DATABASE_URL": "postgresql://localhost/another_repo",
        "OP_SERVICE_ACCOUNT_TOKEN": "ops_unscoped",
        "VENTURES_OP_SERVICE_ACCOUNT_TOKEN": "ops_sibling",
        "RAILWAY_MCP_TOKEN": "management",
        "CLERK_SECRET_KEY": "stale",
        "BACKGROUND_AUTOMATION_ENABLED": "true",
    }
    monkeypatch.setattr(dev_config.os, "environ", host)
    monkeypatch.setattr(dev_config, "resolve", Mock(side_effect=AssertionError))
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(dev_config.subprocess, "run", run)
    assert dev_config.main([service, "check"]) == 0
    run.assert_called_once()
    command = run.call_args.args[0]
    assert "--locked" in command and command[-2:] == [service, "check"]
    assert "ops_portfolio" not in " ".join(command)
    expected = {"PATH": "/bin", "CODEX_CLOUD": "1", dev_config.CLOUD_TOKEN: "ops_portfolio"}
    if service == "api":
        expected["PORTFOLIO_DATABASE_URL"] = host["PORTFOLIO_DATABASE_URL"]
    assert run.call_args.kwargs["env"] == expected


@pytest.mark.parametrize(
    "extra",
    [
        {dev_config.CLOUD_SETTINGS: "{}"},
        {dev_config.CLOUD_TOKEN: ""},
        {dev_config.CLOUD_TOKEN: "placeholder"},
        {dev_config.CLOUD_TOKEN: "ops_test", "RAILWAY_SERVICE_ID": "service"},
    ],
)
def test_partial_or_conflicting_cloud_setup_fails_closed(monkeypatch, extra, capsys):
    host = {"CODEX_CLOUD": "1", "RAILWAY_MCP_TOKEN": "management", **extra}
    monkeypatch.setattr(dev_config.os, "environ", host)
    monkeypatch.setattr(dev_config, "resolve", Mock(side_effect=AssertionError))
    monkeypatch.setattr(dev_config.subprocess, "run", Mock(side_effect=AssertionError))
    assert dev_config.main(["api", "check"]) == 1
    assert "placeholder" not in str(capsys.readouterr())


def cloud_client(names, values):
    client = fake_client(names, values)
    for i, env in enumerate(client.environments.list.return_value):
        env.id = f"environment-{i}"
    client.vaults = SimpleNamespace(list=AsyncMock(return_value=[]))
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "names",
    [
        [],
        [reader.WEB],
        [reader.BACKEND],
        [reader.WEB, reader.WEB],
        [reader.BACKEND, "unexpected"],
        [reader.WEB, reader.BACKEND, "extra"],
        [reader.WEB, reader.BACKEND, reader.WEB],
    ],
)
async def test_wrong_cloud_grants_stop_before_secret_read(names):
    client = cloud_client(names, PAIR)
    with pytest.raises(reader.ConfigError):
        await reader.read_settings(client, "web", cloud=True)
    client.environments.list_secrets.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["vault", "duplicate-id"])
async def test_extra_vault_or_duplicate_id_stops_before_secret_read(problem):
    client = cloud_client([reader.WEB, reader.BACKEND], PAIR)
    if problem == "vault":
        client.vaults.list.return_value = [object()]
    else:
        client.environments.list.return_value[1].id = "environment-0"
    with pytest.raises(reader.ConfigError):
        await reader.read_settings(client, "web", cloud=True)
    client.environments.list_secrets.assert_not_awaited()


@pytest.mark.parametrize("service", ["web", "api", "mcp"])
def test_claude_session_gets_no_key_that_reaches_real_accounts(monkeypatch, capfd, service):
    host = {"PATH": "/bin", "CLAUDE_CODE_REMOTE": "true", dev_config.CLOUD_TOKEN: "ops_test"}
    monkeypatch.setattr(dev_config.os, "environ", host)
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(dev_config.subprocess, "run", run)
    assert dev_config.main([service, "check"]) == 0
    assert run.call_args.kwargs["env"] == host

    stored = PAIR if service == "web" else dict.fromkeys(reader.SECRETS["api"], "real")
    stored = stored | (BACKEND_PAIR if service != "web" else {})
    client = cloud_client([reader.WEB, reader.BACKEND], stored)
    monkeypatch.setitem(
        sys.modules,
        "onepassword",
        SimpleNamespace(Client=SimpleNamespace(authenticate=AsyncMock(return_value=client))),
    )
    monkeypatch.setattr(reader, "service_token", Mock(side_effect=AssertionError))
    monkeypatch.setattr(sys, "argv", ["onepassword_dev.py", service, "check"])
    launch = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "launch", launch)
    assert reader.main() == 0
    env, values = launch.call_args.args[2:4]
    for given in (env, values):
        passed_on = {k for k, v in stored.items() if given.get(k) == v}
        assert passed_on and passed_on <= reader.CLAUDE_KEYS
    if service != "mcp":
        assert dev_config.validate(service, env) == []
    assert ("TWILIO_AUTH_TOKEN" in capfd.readouterr().out) is (service == "api")


@pytest.mark.parametrize("service", ["web", "api", "mcp"])
def test_cloud_resolves_the_right_environment_then_filters_the_child(monkeypatch, service):
    host = {
        "CODEX_CLOUD": "1",
        dev_config.CLOUD_TOKEN: "ops_portfolio",
        "DATABASE_URL": "postgresql://localhost/another_repo",
        "SERNIA_MCP_DISABLE_AUTH": "true",
        "BACKGROUND_AUTOMATION_ENABLED": "true",
        "VENTURES_OP_SERVICE_ACCOUNT_TOKEN": "ops_unrelated",
        "RAILWAY_MCP_TOKEN": "management",
    }
    values = PAIR if service == "web" else BACKEND_PAIR | {"AGENT_MESSAGING_KEY": "local"}
    client = cloud_client([reader.BACKEND, reader.WEB], values)
    authenticate = AsyncMock(return_value=client)
    monkeypatch.setitem(
        sys.modules,
        "onepassword",
        SimpleNamespace(Client=SimpleNamespace(authenticate=authenticate)),
    )
    monkeypatch.setattr(reader, "service_token", Mock(side_effect=AssertionError))
    monkeypatch.setattr(worktree.Checkout, "find", Mock(side_effect=AssertionError))
    monkeypatch.setattr(reader.os, "environ", host)
    monkeypatch.setattr(sys, "argv", ["onepassword_dev.py", service, "check"])
    launch = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "launch", launch)
    assert reader.main() == 0
    assert authenticate.await_args.kwargs["auth"] == "ops_portfolio"
    assert dev_config.CLOUD_TOKEN not in host
    client.vaults.list.assert_awaited_once()
    selected = "environment-1" if service == "web" else "environment-0"
    client.environments.list_secrets.assert_awaited_once_with(selected, reveal=True)
    env = launch.call_args.args[2]
    assert env["PORTFOLIO_CONFIG_SOURCE"] == "1password" and env["PYTHON_DOTENV_DISABLED"] == "1"
    assert not any(k.endswith("_SERVICE_ACCOUNT_TOKEN") for k in env)
    assert (
        not {
            dev_config.CLOUD_SETTINGS,
            "RAILWAY_MCP_TOKEN",
            "AGENT_MESSAGING_KEY",
            "SERNIA_MCP_DISABLE_AUTH",
        }
        & env.keys()
    )
    if service == "api":
        assert API_ROUTES.items() <= env.items() and not MCP_ROUTES.keys() & env.keys()
        assert (
            env["DATABASE_URL"] == env["DATABASE_URL_UNPOOLED"] == worktree.LOCAL_URL + "portfolio"
        )
        assert env["PORT"] == "8100" and env["BACKGROUND_AUTOMATION_ENABLED"] == "false"
        assert "SERNIA_MCP_INTERNAL_BEARER_TOKEN" not in env
    else:
        assert not API_ROUTES.keys() & env.keys() and "DATABASE_URL" not in env
        if service == "web":
            assert env["BACKEND_PORT"] == "8100" and not MCP_ROUTES.keys() & env.keys()
        else:
            assert MCP_ROUTES.items() <= env.items() and "CLERK_SECRET_KEY" not in env


@pytest.mark.parametrize("key", ["SERNIA_TEAM_PHONE", "TWILIO_ESCALATION_FROM_NUMBER"])
def test_missing_route_cannot_fall_back_to_old_cloud_json(monkeypatch, key, capsys):
    monkeypatch.setenv("CODEX_CLOUD", "1")
    monkeypatch.setenv(dev_config.CLOUD_SETTINGS, json.dumps({"api": API_ROUTES}))
    monkeypatch.setattr(sys, "argv", ["onepassword_dev.py", "api", "start"])
    values = dict.fromkeys(dev_config.REQUIRED["api"], "configured") | API_ROUTES
    del values[key]
    monkeypatch.setattr(reader, "fetch", AsyncMock(return_value=values))
    monkeypatch.setattr(dev_config, "run", Mock(side_effect=AssertionError))
    assert reader.main() == 1
    output = capsys.readouterr()
    assert f"{key}: missing" in output.out
    assert not any(value in str(output) for value in API_ROUTES.values())


def test_cloud_inputs_without_cloud_context_do_not_select_a_local_source(monkeypatch):
    monkeypatch.setattr(dev_config.os, "environ", {dev_config.CLOUD_TOKEN: "ops_cloud"})
    monkeypatch.setattr(dev_config, "resolve", Mock(side_effect=AssertionError))
    monkeypatch.setattr(dev_config, "onepassword", Mock(side_effect=AssertionError))
    assert dev_config.main(["web", "check"]) == 1


def test_unmigrated_cloud_preserves_railway_and_identifies_source(monkeypatch, capsys):
    monkeypatch.setattr(dev_config.os, "environ", {"CODEX_ENVIRONMENT_ID": "task"})
    monkeypatch.setattr(dev_config, "fetch", Mock(return_value=PAIR))
    assert dev_config.main(["web", "check"]) == 0
    assert "web source: railway" in capsys.readouterr().out


def test_cloud_api_only_accepts_loopback_database(monkeypatch):
    monkeypatch.setattr(reader.os, "environ", {"CODEX_CLOUD": "1"})
    monkeypatch.setenv("PORTFOLIO_DATABASE_URL", "postgresql://example.invalid/remote")
    env = dev_config.environment("api", reader.checkout_settings("api", None), {}, "1password")
    with pytest.raises(dev_config.ConfigError, match="local PostgreSQL"):
        dev_config.validate_runtime("api", env)


@pytest.mark.asyncio
async def test_embedded_mcp_gets_only_the_development_oauth_tuple(monkeypatch):
    monkeypatch.setenv("PORTFOLIO_EMBED_MCP", "1")
    local = await reader.read_settings(fake_client([reader.BACKEND], BACKEND_PAIR), "api")
    assert set(local) & dev_config.MCP_KEYS == reader.EMBEDDED_MCP_KEYS | {"CLICKUP_API_KEY"}
    assert MCP_ROUTES.items() <= local.items()
    assert "SERNIA_MCP_INTERNAL_BEARER_TOKEN" not in local
    assert reader.embed_mcp("api", True) is False
    assert reader.embed_mcp("web", False) is False
    for incomplete in [
        {**BACKEND_PAIR, "FASTMCP_SERVER_AUTH_CLERK_DOMAIN": "clerk.example.com"},
        {k: v for k, v in BACKEND_PAIR.items() if k != "FASTMCP_SERVER_AUTH_CLERK_CLIENT_ID"},
    ]:
        with pytest.raises(reader.ConfigError):
            await reader.read_settings(fake_client([reader.BACKEND], incomplete), "api")


def test_embedded_mcp_port_follows_worktree_and_never_trusts_caller_origin(monkeypatch, tmp_path):
    configure_pilot(monkeypatch)
    monkeypatch.setenv("PORTFOLIO_EMBED_MCP", "1")
    monkeypatch.setenv("SERNIA_MCP_BASE_URL", "https://wrong.example")
    monkeypatch.setenv("SERNIA_AI_LOCAL_MCP_TOOLS", "showings_read")
    monkeypatch.setattr(sys, "argv", ["onepassword_dev.py", "api", "check"])
    checkout = SimpleNamespace(git_dir="linked", common="main", main=tmp_path, root=tmp_path)
    monkeypatch.setattr(worktree.Checkout, "find", lambda _: checkout)
    monkeypatch.setattr(
        worktree,
        "read_state",
        lambda _: {"api_port": 8030, "database": "isolated"},
    )
    monkeypatch.setattr(reader, "fetch", AsyncMock(return_value=BACKEND_PAIR))
    launch = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "launch", launch)
    assert reader.main() == 0
    env = launch.call_args.args[2]
    assert env["SERNIA_AI_LOCAL_MCP_TOOLS"] == "showings_read"
    assert env["SERNIA_MCP_BASE_URL"] == "http://localhost:8030"
    assert MCP_ROUTES.items() <= env.items()
    assert env["SERNIA_MCP_HOSTNAME"] == "localhost"
    assert env["SERNIA_MCP_CLERK_OAUTH_CLIENT_ID"] == "client"
    assert "SERNIA_MCP_INTERNAL_BEARER_TOKEN" not in env
