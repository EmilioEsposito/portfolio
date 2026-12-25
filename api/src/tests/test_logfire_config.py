"""Tests for Logfire configuration helpers.

Regression coverage for the "Error-level records (non-local)" alert firing on
local development errors: the worktree launcher sets RAILWAY_ENVIRONMENT_NAME
to an empty string, which used to reach Logfire as environment="" and be
stored as a NULL environment that the alert counts as non-local.
"""

import asyncio
import os
from unittest.mock import patch

import pytest
from logfire.testing import capfire as capfire
from opentelemetry import baggage, propagate

from api.src.utils import logfire_config
from api.src.utils.background_tasks import create_logged_task
from api.src.utils.logfire_config import ensure_logfire_configured, resolve_environment


class TestResolveEnvironment:
    def test_absent_variable_falls_back_to_local(self):
        with patch.dict(os.environ, {}, clear=True):
            assert resolve_environment() == "local"

    def test_empty_variable_falls_back_to_local(self):
        """The worktree launcher's empty-string sentinel must not become NULL."""
        with patch.dict(os.environ, {"RAILWAY_ENVIRONMENT_NAME": ""}, clear=True):
            assert resolve_environment() == "local"

    def test_hosted_environment_is_preserved(self):
        for name in ("production", "development", "portfolio-pr-321"):
            with patch.dict(os.environ, {"RAILWAY_ENVIRONMENT_NAME": name}, clear=True):
                assert resolve_environment() == name

    def test_explicit_argument_wins_over_environment(self):
        with patch.dict(os.environ, {"RAILWAY_ENVIRONMENT_NAME": "production"}, clear=True):
            assert resolve_environment("verification") == "verification"

    def test_explicit_empty_argument_falls_through_to_environment(self):
        with patch.dict(os.environ, {"RAILWAY_ENVIRONMENT_NAME": "production"}, clear=True):
            assert resolve_environment("") == "production"

    def test_never_returns_empty(self):
        """Logfire stores an empty environment as NULL, so never emit one."""
        for env in ({}, {"RAILWAY_ENVIRONMENT_NAME": ""}):
            with patch.dict(os.environ, env, clear=True):
                assert resolve_environment() != ""
                assert resolve_environment("") != ""


@pytest.mark.parametrize("commit", ["11fe" * 10, ""])
def test_a_record_says_which_commit_it_came_from(monkeypatch, commit):
    """Without it, nobody notices that an error still happens after its fix."""

    class Configured(Exception):
        """Stops here, because the rest would change logging for all tests."""

    def configure(**given):
        raise Configured(given["service_version"])

    monkeypatch.setattr(logfire_config, "_CONFIGURED", False)
    monkeypatch.setattr(logfire_config.logfire, "configure", configure)
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", commit)
    with pytest.raises(Configured) as configured:
        ensure_logfire_configured()
    assert configured.value.args == (commit or None,)


def test_a_caller_cannot_write_into_our_records():
    """Logfire copies OpenTelemetry's baggage onto every record of a request."""
    ensure_logfire_configured(mode="test")
    assert not baggage.get_all(propagate.extract({"baggage": "job_name=anything"}))


@pytest.mark.asyncio
async def test_a_failed_background_task_says_what_failed_and_where(capfire):
    async def broken():
        raise KeyError("sample")

    await asyncio.wait([create_logged_task(broken(), name="sample")])
    records = capfire.exporter.exported_spans
    (failure,) = [r for r in records if r.name == "background task failed: {task_name}"]
    (exception,) = failure.events
    assert exception.attributes["exception.type"] == "KeyError"
    assert "in broken\n" in exception.attributes["exception.stacktrace"]
