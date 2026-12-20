"""The opt-in local web reader must never need real Keychain or network access here."""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import dev_config, worktree
from scripts import onepassword_web as pilot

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
@pytest.mark.parametrize(
    "names", [[], ["wrong"], [pilot.ENVIRONMENT, "extra"], [pilot.ENVIRONMENT] * 2]
)
async def test_unexpected_grants_never_read_secrets(names):
    client = fake_client(names, PAIR)
    with pytest.raises(pilot.PilotError):
        await pilot.read_pair(client)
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
    with pytest.raises(pilot.PilotError) as error:
        await pilot.read_pair(fake_client([pilot.ENVIRONMENT], values))
    assert "example" not in str(error.value)


@pytest.mark.asyncio
async def test_discover_once_and_read_exact_id():
    client = fake_client([pilot.ENVIRONMENT], PAIR)
    assert await pilot.read_pair(client) == PAIR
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


def test_mixed_check_does_not_give_bootstrap_credentials_to_uv(monkeypatch):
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
    monkeypatch.setattr(dev_config, "web_pilot", Mock(side_effect=AssertionError))
    assert dev_config.main(["api", "start"]) == 0
    command, _, child, _ = run.call_args.args
    assert "uvicorn" in command and "--no-access-log" in command
    assert child["PORTFOLIO_CONFIG_SOURCE"] == "local"
    assert "PORTFOLIO_WEB_CONFIG_SOURCE" not in child


def configure_pilot(monkeypatch):
    monkeypatch.setitem(sys.modules, "dev_config", dev_config)
    monkeypatch.setitem(sys.modules, "worktree", worktree)
    monkeypatch.setattr(sys, "argv", ["onepassword_web.py", "check"])
    monkeypatch.setattr(
        worktree.Checkout, "find", lambda _: SimpleNamespace(git_dir="linked", common="main")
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
    monkeypatch.setattr(pilot, "fetch", AsyncMock(return_value=PAIR))
    assert pilot.main() == 0
    env = launcher.call_args.args[2]
    assert env["VITE_PORT"] == "5203" and env["BACKEND_PORT"] == "8030"
    assert env["CLERK_SECRET_KEY"] == PAIR["CLERK_SECRET_KEY"]
    assert env["PYTHON_DOTENV_DISABLED"] == "1"
    assert not {"OP_SERVICE_ACCOUNT_TOKEN", "DATABASE_URL", "RAILWAY_MCP_TOKEN"} & env.keys()


def test_primary_checkout_keeps_explicit_port_overrides(monkeypatch):
    configure_pilot(monkeypatch)
    monkeypatch.setattr(
        worktree.Checkout, "find", lambda _: SimpleNamespace(git_dir="main", common="main")
    )
    monkeypatch.setattr(pilot, "fetch", AsyncMock(return_value=PAIR))
    launch = Mock(return_value=0)
    monkeypatch.setattr(dev_config, "launch", launch)
    assert pilot.main() == 0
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
        dev_config.web_pilot("start", "local", host)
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
    monkeypatch.setattr(pilot, "fetch", AsyncMock(side_effect=error))
    launch = Mock()
    monkeypatch.setattr(dev_config, "launch", launch)
    assert pilot.main() == 1
    launch.assert_not_called()
    assert "raw-secret" not in str(capsys.readouterr())


@pytest.mark.parametrize("secret", ["wrong", "", "ops_synthetic"])
def test_token_is_read_only_from_matching_keychain_item(monkeypatch, secret):
    monkeypatch.setattr(pilot.sys, "platform", "darwin")
    monkeypatch.setenv("OP_SERVICE_ACCOUNT_TOKEN", "ops_unrelated")
    run = Mock(return_value=SimpleNamespace(stdout=secret + "\n"))
    monkeypatch.setattr(pilot.subprocess, "run", run)
    if secret.startswith("ops_"):
        assert pilot.service_token() == secret
    else:
        with pytest.raises(pilot.PilotError):
            pilot.service_token()
    assert run.call_args.args[0] == [
        "/usr/bin/security",
        "find-generic-password",
        "-s",
        pilot.KEYCHAIN_SERVICE,
        "-a",
        pilot.KEYCHAIN_ACCOUNT,
        "-w",
    ]
    assert run.call_args.kwargs["stdout"] == pilot.subprocess.PIPE
    assert run.call_args.kwargs["stderr"] == pilot.subprocess.DEVNULL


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
