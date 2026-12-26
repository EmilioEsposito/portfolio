"""Shared Quo contact cache and standalone client. The API supplies its own client factory."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable

import httpx
import logfire

from sernia_mcp.core.quo.recipients import sms_contact

_CONTACT_CACHE_TTL = 300  # 5 minutes
_contact_cache: list[dict] = []
_cache_ts: float = float("-inf")
_cache_generation = 0
_minimum_fetch_time = float("-inf")
_refresh_lock = asyncio.Lock()


def build_quo_client() -> httpx.AsyncClient:
    """Return a fresh AsyncClient for the OpenPhone API.

    Use inside ``async with`` so connections close cleanly. The rate-limited
    transport keeps bursty parallel reads under OpenPhone's per-key rate limit
    (see ``rate_limit.py``).
    """
    from sernia_mcp.clients.rate_limit import build_rate_limited_transport

    api_key = os.environ.get("QUO_API_KEY_PORTFOLIO", "")
    if not api_key:
        logfire.warn("QUO_API_KEY_PORTFOLIO not set — Quo tool calls will fail")
    return httpx.AsyncClient(
        base_url="https://api.openphone.com",
        headers={"Authorization": api_key},
        timeout=30,
        transport=build_rate_limited_transport(),
    )


def require_current_contacts() -> None:
    """The next lookup must use a directory fetched after this point.

    SMS gates cannot rely on the read cache. A Quo user or another worker
    can change a number without invalidating this process's cache. Unlike a
    mutation, a new reader shouldn't force in-flight lookups to restart.
    """
    global _minimum_fetch_time
    _minimum_fetch_time = time.monotonic()


async def get_all_contacts(
    client: httpx.AsyncClient | None = None,
    *,
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> list[dict]:
    """Return all OpenPhone contacts, cached for ``_CONTACT_CACHE_TTL`` seconds."""
    global _contact_cache, _cache_ts

    async def _fetch(c: httpx.AsyncClient) -> list[dict]:
        contacts: list[dict] = []
        page_token: str | None = None
        while True:
            params: dict = {"maxResults": 50}
            if page_token:
                params["pageToken"] = page_token
            resp = await c.get("/v1/contacts", params=params)
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                raise httpx.TransportError("Incomplete Quo contact page. Try again.")
            contacts.extend(data["data"])
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return contacts

    # A write on either surface can invalidate the cache in the middle of
    # pagination. Never publish that stale snapshot for SMS recipient routing.
    async with _refresh_lock:
        if (
            _contact_cache
            and _cache_ts >= _minimum_fetch_time
            and time.monotonic() - _cache_ts < _CONTACT_CACHE_TTL
        ):
            return _contact_cache
        for _ in range(3):
            generation = _cache_generation
            started = time.monotonic()
            if client is not None:
                all_contacts = await _fetch(client)
            else:
                async with (client_factory or build_quo_client)() as c:
                    all_contacts = await _fetch(c)

            if generation == _cache_generation:
                _contact_cache = all_contacts
                _cache_ts = started
                logfire.info("openphone contact cache refreshed", count=len(all_contacts))
                return all_contacts
        raise httpx.TransportError("Quo contacts changed repeatedly during lookup. Try again.")


def invalidate_contact_cache() -> None:
    """Force a refresh on next access. Call after any contact mutation."""
    global _cache_ts, _cache_generation
    _cache_generation += 1
    _cache_ts = float("-inf")


async def find_contacts_by_phone(
    phone: str,
    client: httpx.AsyncClient | None = None,
) -> list[dict]:
    """Return all OpenPhone contacts whose phoneNumbers contain ``phone``."""
    return contacts_matching_phone(await get_all_contacts(client), phone)


def contacts_matching_phone(contacts: list[dict], phone: str) -> list[dict]:
    """Quo may return a number as a string or an object with a value."""
    matches: list[dict] = []
    for contact in contacts:
        for pn in contact.get("defaultFields", {}).get("phoneNumbers", []) or []:
            val = pn.get("value") if isinstance(pn, dict) else pn
            if val == phone:
                matches.append(contact)
                break
    return matches


async def find_contact_by_phone(
    phone: str,
    client: httpx.AsyncClient | None = None,
) -> dict | None:
    """Resolve a contact for SMS without choosing among conflicting team records."""
    return sms_contact(phone, await find_contacts_by_phone(phone, client))
