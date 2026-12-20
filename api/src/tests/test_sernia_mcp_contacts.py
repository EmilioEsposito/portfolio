"""The connector and Sernia AI must never resurrect stale contact routing."""

import asyncio

import httpx
import pytest
from sernia_mcp.clients import quo

from api.src.open_phone import service

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def cache(monkeypatch):
    monkeypatch.setattr(quo, "_refresh_lock", asyncio.Lock())
    monkeypatch.setattr(quo, "_contact_cache", [])
    monkeypatch.setattr(quo, "_cache_ts", float("-inf"))
    monkeypatch.setattr(quo, "_cache_generation", 0)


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
