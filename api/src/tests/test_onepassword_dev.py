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


def test_pilot_rolls_back_only_explicitly(monkeypatch, tmp_path):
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
    assert dev_config.main(["web", "check"]) == 0
    run.assert_called_once()


BACKEND_PAIR = {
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
        "CLERK_SECRET_KEY",
        "SESSION_SECRET_KEY",
        "PORTFOLIO_OPENROUTER_API_KEY",
        "CLICKUP_API_KEY",
    }
    assert set(mcp) == set(BACKEND_PAIR) - set(api) | {"CLICKUP_API_KEY"}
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
    ],
)
@pytest.mark.asyncio
async def test_backend_environment_cannot_set_deployment_or_safety_overrides(bad_key):
    client = fake_client([reader.BACKEND], BACKEND_PAIR | {bad_key: "untrusted"})
    with pytest.raises(reader.ConfigError):
        await reader.read_settings(client, "api")


@pytest.mark.parametrize("service", ["api", "mcp"])
def test_local_settings_cannot_supply_credentials(service, tmp_path):
    d = tmp_path / ".local"
    d.mkdir()
    path = d / "dev-settings.json"
    path.write_text(json.dumps({service: {"CLICKUP_API_KEY": "untrusted"}}))
    with pytest.raises(reader.ConfigError) as error:
        reader.local_settings(tmp_path, service)
    assert "untrusted" not in str(error.value)


@pytest.mark.parametrize("service", ["api", "web", "mcp"])
def test_checkout_owns_ports_and_auth_policy(monkeypatch, tmp_path, service):
    configure_pilot(monkeypatch)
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
        assert env["PORT"] == "8030" and env["BACKGROUND_AUTOMATION_ENABLED"] == "false"
        assert (
            env["DATABASE_URL"] == env["DATABASE_URL_UNPOOLED"] == worktree.LOCAL_URL + "isolated"
        )
        assert env["GOOGLE_OAUTH_REDIRECT_URI"] == "http://localhost:8030/api/oauth/callback"
    else:
        assert "DATABASE_URL" not in env and "BACKGROUND_AUTOMATION_ENABLED" not in env
        if service == "mcp":
            assert env["SERNIA_MCP_BASE_URL"] == "http://localhost:19009"
            assert env["PORT"] == "19009"
        else:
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
        },
    )
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(dev_config.subprocess, "run", run)
    assert dev_config.main([service, "check"]) == 0
    command = run.call_args.args[0]
    assert command[-3:] == [str(dev_config.ROOT / "scripts/onepassword_dev.py"), service, "check"]
    assert run.call_args.kwargs["env"] == {"PATH": "/usr/bin"}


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
