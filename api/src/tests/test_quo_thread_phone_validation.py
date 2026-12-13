"""get_thread_messages_impl rejects malformed phone numbers without calling Quo."""

from unittest.mock import AsyncMock

import httpx
import pytest

from api.src.sernia_ai.tools import quo_tools


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phone_number",
    [
        "+141234?",
        ["+141234?", "+141234?"],
        ["+14125551234", "4125551234"],
        "+1 412 555 1234",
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


@pytest.mark.parametrize("phone", ["+14125551234", "+442071838750", "+12152641145"])
def test_e164_pattern_accepts_valid_numbers(phone):
    assert quo_tools._E164_RE.fullmatch(phone)
