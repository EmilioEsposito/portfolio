"""Preview links and automatic reads on the signed-in team dashboard."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from api.src.showing_bookings import google_oauth
from api.src.team_tasks import routes, sources
from api.src.utils import team_links

PR = "https://react-router-portfolio-pr-42.up.railway.app"
INTEGRATION = "https://react-router-integration.up.railway.app"


@pytest.mark.parametrize(
    "mode, environment, origin",
    [
        ("isolated", "portfolio-pr-42", PR),
        ("isolated", "pr-42-test", "https://react-router-pr-42-test.up.railway.app"),
        ("integration", "integration", INTEGRATION),
    ],
)
def test_links_stay_on_the_preview_without_enabling_calendar_oauth(
    monkeypatch, mode, environment, origin
):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", environment)
    monkeypatch.setenv("PORTFOLIO_PREVIEW_MODE", mode)
    monkeypatch.setenv("SHOWING_PUBLIC_BASE_URL", origin + "/")
    assert team_links.team_url(team_links.CHAT_PATH) == f"{origin}/team/chat"
    assert google_oauth.allowed_origin(origin) is None


@pytest.mark.parametrize(
    "mode, environment, origin, expected",
    [
        ("isolated", "production", PR, team_links.PRODUCTION_BASE_URL),
        ("integration", "development", INTEGRATION, team_links.DEVELOPMENT_BASE_URL),
        ("isolated", "", PR, team_links.LOCAL_BASE_URL),
        ("", "portfolio-pr-42", PR, team_links.LOCAL_BASE_URL),
        ("integration", "portfolio-pr-42", PR, team_links.LOCAL_BASE_URL),
        ("isolated", "integration", INTEGRATION, team_links.LOCAL_BASE_URL),
        ("isolated", "portfolio-pr-43", PR, team_links.LOCAL_BASE_URL),
        ("isolated", "portfolio-pr-42", PR + ".example.com", team_links.LOCAL_BASE_URL),
        ("isolated", "portfolio-pr-42", PR + "/path", team_links.LOCAL_BASE_URL),
        ("isolated", "portfolio-pr-42", PR.replace("https:", "http:"), team_links.LOCAL_BASE_URL),
    ],
)
def test_preview_origin_requires_the_right_mode_and_environment(
    monkeypatch, mode, environment, origin, expected
):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", environment)
    monkeypatch.setenv("PORTFOLIO_PREVIEW_MODE", mode)
    monkeypatch.setenv("SHOWING_PUBLIC_BASE_URL", origin)
    assert team_links.base_url() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "clickup, quo", [("disabled", None), (None, "disabled"), (" ", " DISABLED ")]
)
async def test_dashboard_skips_unconfigured_providers(monkeypatch, clickup, quo):
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "portfolio-pr-42")
    monkeypatch.setenv("PORTFOLIO_PREVIEW_MODE", "isolated")
    for name, key in (("CLICKUP_API_KEY", clickup), ("QUO_API_KEY_PORTFOLIO", quo)):
        if key is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, key)
    client = Mock(side_effect=AssertionError("Unexpected provider request"))
    monkeypatch.setattr(sources.httpx, "AsyncClient", client)
    view = await routes.list_open_tasks(SimpleNamespace(email_addresses=[]))
    client.assert_not_called()
    assert view.tasks == []
    assert view.unavailable == ["clickup", "quo"]
    assert all(item.state == "unavailable" for item in view.clickup_lists)


def test_calendar_callback_needs_explicit_integration_opt_in(monkeypatch):
    monkeypatch.setenv("SHOWING_INTEGRATION_OAUTH_ENABLED", "true")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "integration")
    monkeypatch.setenv("PORTFOLIO_PREVIEW_MODE", "integration")
    monkeypatch.setenv("SHOWING_PUBLIC_BASE_URL", INTEGRATION)
    assert google_oauth.redirect_uri(INTEGRATION) == INTEGRATION + google_oauth.CALLBACK_PATH
    for bad in [
        PR,
        team_links.PRODUCTION_BASE_URL,
        team_links.DEVELOPMENT_BASE_URL,
        team_links.LOCAL_BASE_URL,
        INTEGRATION + ".example.org",
    ]:
        assert google_oauth.allowed_origin(bad) is None
    monkeypatch.setenv("PORTFOLIO_PREVIEW_MODE", "isolated")
    assert google_oauth.allowed_origin(INTEGRATION) is None
    monkeypatch.delenv("PORTFOLIO_PREVIEW_MODE")
    assert google_oauth.allowed_origin(INTEGRATION) is None
