"""Only emit a provider and a category on real verification failures."""

import ssl
from unittest.mock import Mock

import httpx
import pytest

from sernia_mcp.clients import rate_limit, tls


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
    tls.report_certificate_failure("clickup", httpx.ConnectError("certificate"))
    tls.report_certificate_failure("clickup", ssl.SSLError("protocol error"))
    alert.assert_not_called()


async def test_quo_only_reports_terminal_failure(monkeypatch):
    alert = Mock()
    monkeypatch.setattr(tls.logfire, "error", alert)
    monkeypatch.setattr(rate_limit, "BASE_BACKOFF", 0)
    attempts = 0

    def fail(request):
        nonlocal attempts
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
