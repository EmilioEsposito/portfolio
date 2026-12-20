"""get_thread_messages_impl rejects malformed phone numbers without calling Quo."""

from unittest.mock import AsyncMock

import httpx
import pytest
from sernia_mcp.core.quo.contacts import _E164_RE

from api.src.sernia_ai.tools import quo_tools


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phone_number",
    [
        "+141234?",
        ["+141234?", "+141234?"],
        ["+14125550123", "4125550123"],
        "+1 412 555 0123",
        "+0123456789",
    ],
)
async def test_invalid_phone_returns_message_without_api_calls(monkeypatch, phone_number):
    get_all_contacts = AsyncMock(return_value=[])
    monkeypatch.setattr(quo_tools, "get_all_contacts", get_all_contacts)

    def _fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unexpected Quo request: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_fail)) as client:
        result = await quo_tools.get_thread_messages_impl(client, phone_number)

    assert result.startswith("Invalid phone number(s):")
    assert "E.164" in result
    get_all_contacts.assert_not_awaited()


@pytest.mark.parametrize("phone", ["+14125550123", "+447700900123", "+12155550199"])
def test_e164_pattern_accepts_valid_numbers(phone):
    assert _E164_RE.fullmatch(phone)
