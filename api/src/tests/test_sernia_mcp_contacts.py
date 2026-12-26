"""The connector and Sernia AI must never resurrect stale contact routing."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from sernia_mcp.clients import quo
from sernia_mcp.core.errors import ValidationError
from sernia_mcp.core.quo import send_sms

from api.src.open_phone import service
from api.src.sernia_ai.tools import quo_tools
from api.src.sernia_ai.triggers import ai_sms_event_trigger as trigger

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def cache(monkeypatch):
    monkeypatch.setattr(quo, "_refresh_lock", asyncio.Lock())
    monkeypatch.setattr(quo, "_contact_cache", [])
    monkeypatch.setattr(quo, "_cache_ts", float("-inf"))
    monkeypatch.setattr(quo, "_cache_generation", 0)
    monkeypatch.setattr(quo, "_minimum_fetch_time", float("-inf"))


@pytest.mark.parametrize("first,second", [(service, quo), (quo, service)])
async def test_invalidation_during_pagination_invalidates_both_readers(first, second):
    started, resume = asyncio.Event(), asyncio.Event()
    pages = []
    number = "+15551230000"
    old = {"id": "former", "defaultFields": {"phoneNumbers": [{"value": number}]}}
    new = {"id": "current", "defaultFields": {"phoneNumbers": [number]}}

    async def fetch(request):
        pages.append(request.url.params.get("pageToken"))
        if len(pages) == 1:
            return httpx.Response(200, json={"data": [old], "nextPageToken": "tail"})
        if len(pages) == 2:
            started.set()
            await resume.wait()
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"data": [new]})

    async with (
        asyncio.timeout(3),
        httpx.AsyncClient(
            transport=httpx.MockTransport(fetch), base_url="https://quo.test"
        ) as client,
    ):
        pending = asyncio.create_task(first.find_contacts_by_phone(number, client))
        await started.wait()
        second.invalidate_contact_cache()
        fresh = asyncio.create_task(second.find_contacts_by_phone(number, client))
        resume.set()
        assert await asyncio.gather(pending, fresh) == [[new], [new]]
        assert await service.get_all_contacts(client) == await quo.get_all_contacts(client) == [new]
        assert pages == [None, "tail", None]


async def test_churn_fails_closed_instead_of_using_a_stale_number():
    calls = 0

    def fetch(_request):
        nonlocal calls
        calls += 1
        quo.invalidate_contact_cache()
        return httpx.Response(200, json={"data": [{"id": "old"}]})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(fetch), base_url="https://quo.test"
    ) as client:
        with pytest.raises(httpx.TransportError):
            await service.get_all_contacts(client)
    assert calls == 3 and not quo._contact_cache


FIRST = "+14125550121"
SECOND = "+14125550122"


def team_contact(phone):
    return {
        "id": "test-" + phone[-2:],
        "defaultFields": {"company": trigger.QUO_INTERNAL_COMPANY, "phoneNumbers": [phone]},
    }


def directory_client(fetch):
    return httpx.AsyncClient(transport=httpx.MockTransport(fetch), base_url="https://quo.test")


async def test_each_gate_refreshes_once_for_the_group(monkeypatch):
    contacts = [team_contact(FIRST), team_contact(SECOND)]
    calls = []

    def fetch(request):
        assert request.method == "GET" and request.url.path == "/v1/contacts"
        calls.append(request)
        return httpx.Response(200, json={"data": contacts})

    monkeypatch.setattr(send_sms, "build_quo_client", lambda: directory_client(fetch))
    async with directory_client(fetch) as client:
        group = await quo_tools.resolve_group_sms_routing([FIRST, SECOND], client)
        assert group.all_internal and len(calls) == 1

        # Changes made directly in Quo do not invalidate this process's cache.
        contacts[1]["defaultFields"]["role"] = " Lead "
        with pytest.raises(ValidationError, match="internal team members and external"):
            await send_sms.resolve_group_sms_routing_core([FIRST, SECOND])
        assert len(calls) == 2

        contacts[0]["defaultFields"]["company"] = "Vendor"
        result = await quo_tools.resolve_sms_routing(FIRST, client)
        assert not result.is_internal and len(calls) == 3
        contacts[0]["defaultFields"]["phoneNumbers"] = []
        assert (await quo_tools.resolve_sms_routing(FIRST, client)).startswith("Blocked:")
        assert len(calls) == 4


@pytest.mark.parametrize("other_company", ["Tenant", trigger.QUO_INTERNAL_COMPANY])
@pytest.mark.parametrize("reverse", [True, False])
async def test_ambiguous_staff_number_blocked_before_routing(monkeypatch, other_company, reverse):
    other = {
        "id": "test-duplicate",
        "defaultFields": {"company": other_company, "phoneNumbers": [{"value": FIRST}]},
    }
    matches = [team_contact(FIRST), other]
    if reverse:
        matches.reverse()

    def fetch(request):
        assert request.method == "GET"
        if not request.url.params.get("pageToken"):
            return httpx.Response(200, json={"data": matches[:1], "nextPageToken": "last"})
        return httpx.Response(200, json={"data": matches[1:]})

    monkeypatch.setattr(send_sms, "build_quo_client", lambda: directory_client(fetch))
    async with directory_client(fetch) as client:
        result = await quo_tools.resolve_sms_routing(FIRST, client)
        assert result.startswith("Blocked: Multiple Quo contacts")
    with pytest.raises(ValidationError, match="Multiple Quo contacts"):
        await send_sms.resolve_sms_routing_core(FIRST)


async def test_sms_command_rechecks_cached_staff_number(monkeypatch):
    contacts = [team_contact(FIRST)]

    def fetch(request):
        assert request.method == "GET" and request.url.path == "/v1/contacts"
        return httpx.Response(200, json={"data": contacts})

    monkeypatch.setattr(service, "_openphone_client", lambda: directory_client(fetch))
    monkeypatch.setattr(trigger, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(trigger, "_is_ai_sms_rate_limited", lambda _: False)
    ignored = AsyncMock()
    monkeypatch.setattr(trigger, "_alert_if_showing_agent", ignored)
    # Stop before loading the thread or opening any possibility of sending.
    monkeypatch.setattr(service, "get_ai_phone_number", AsyncMock(side_effect=AssertionError))
    assert await trigger._verify_internal_contact(FIRST)
    contacts[0]["defaultFields"]["role"] = "Lead"
    await trigger.handle_ai_sms_event({"from_number": FIRST, "message_text": "Test"})
    ignored.assert_awaited_once_with(FIRST)


async def test_partial_directory_never_authorizes_staff():
    def fetch(request):
        if not request.url.params.get("pageToken"):
            return httpx.Response(
                200, json={"data": [team_contact(FIRST)], "nextPageToken": "tail"}
            )
        return httpx.Response(200, json={"error": "missing page"})

    async with directory_client(fetch) as client:
        result = await quo_tools.resolve_sms_routing(FIRST, client)
        assert "Incomplete Quo contact page" in result
        assert not quo._contact_cache
