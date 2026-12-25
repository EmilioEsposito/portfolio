"""Only emit a provider and a category on real verification failures."""

import ssl
from unittest.mock import Mock

import httpx
import pytest

from sernia_mcp.clients import rate_limit, tls


@pytest.fixture(autouse=True)
def reset_alerts(monkeypatch):
    monkeypatch.setattr(tls, "_next_alert", {})


def test_outage_alerts_are_independent_and_retries_do_not_extend_the_interval(monkeypatch):
    alert = Mock()
    monkeypatch.setattr(tls.logfire, "error", alert)
    now = 0
    monkeypatch.setattr(tls, "monotonic", lambda: now)
    error = ssl.SSLCertVerificationError()
    assert tls.report_certificate_failure("twilio_studio", error)
    now = 3599
    assert tls.report_certificate_failure("twilio_studio", error)
    assert tls.report_certificate_failure("quo", error)
    now = 3600
    assert tls.report_certificate_failure("twilio_studio", error)
    assert [call.kwargs["provider"] for call in alert.call_args_list] == [
        "twilio_studio",
        "quo",
        "twilio_studio",
    ]


def test_nested_requests_error_is_classified_once_without_exception_details(monkeypatch):
    alert = Mock()
    monkeypatch.setattr(tls.logfire, "error", alert)
    cert_error = ssl.SSLCertVerificationError("synthetic private details")
    wrapper = Exception("request")
    wrapper.reason = Exception(cert_error)
    wrapper.__context__ = wrapper
    with pytest.raises(Exception) as error, tls.observe_tls("clickup"):
        raise wrapper
    assert error.value is wrapper
    alert.assert_called_once_with(
        "Outbound TLS certificate verification failed",
        provider="clickup",
        failure_category="certificate_verification",
    )


def test_unrelated_connection_errors_do_not_page(monkeypatch):
    alert = Mock()
    monkeypatch.setattr(tls.logfire, "error", alert)
    assert not tls.report_certificate_failure("clickup", httpx.ConnectError("certificate"))
    assert not tls.report_certificate_failure("clickup", ssl.SSLError("protocol error"))
    alert.assert_not_called()


async def test_quo_only_reports_terminal_failure(monkeypatch):
    alert = Mock()
    monkeypatch.setattr(tls.logfire, "error", alert)
    monkeypatch.setattr(rate_limit, "BASE_BACKOFF", 0)
    attempts = 0

    def fail(request):
        nonlocal attempts
        alert.assert_not_called()
        attempts += 1
        raise httpx.ConnectError("synthetic") from ssl.SSLCertVerificationError()

    transport = rate_limit.RateLimitedTransport(httpx.MockTransport(fail))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("https://example.test")
    assert attempts == rate_limit.MAX_RETRIES + 1
    alert.assert_called_once_with(
        "Outbound TLS certificate verification failed",
        provider="quo",
        failure_category="certificate_verification",
    )
