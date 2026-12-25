"""Direct Quo lookups preserve their fallbacks when a certificate check fails."""

import ssl
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from sernia_mcp.clients import tls

from api.src.open_phone import escalation_context, service
from api.src.sernia_ai import notifications
from api.src.sernia_ai.triggers.ai_sms_event_trigger import _fetch_sms_thread

EVENT = {
    "phone_number_id": "PN1",
    "conversation_id": "CN1",
    "from_number": "+14125550101",
    "event_timestamp": "2026-12-01T17:00:00Z",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lookup,args,expected",
    [
        (service.get_ai_phone_number, (), None),
        (notifications._get_shared_team_phone, (), None),
        (_fetch_sms_thread, ("+14125550101",), []),
        (
            escalation_context.fetch_escalation_history,
            (EVENT,),
            escalation_context.EscalationHistory(status="unavailable"),
        ),
    ],
)
async def test_lookup_reports_certificate_error_once(monkeypatch, lookup, args, expected):
    monkeypatch.setenv("QUO_API_KEY_PORTFOLIO", "synthetic")
    monkeypatch.setattr(service, "_ai_phone_number", None)
    monkeypatch.setattr(notifications, "_shared_team_phone", None)
    monkeypatch.setattr(tls, "_next_alert", {})
    alert = Mock()
    monkeypatch.setattr(tls.logfire, "error", alert)
    error = httpx.ConnectError("synthetic")
    error.__cause__ = ssl.SSLCertVerificationError("private")
    send = AsyncMock(side_effect=error)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)

    assert await lookup(*args) == expected
    send.assert_awaited_once()
    alert.assert_called_once_with(
        "Outbound TLS certificate verification failed",
        provider="quo",
        failure_category="certificate_verification",
    )
