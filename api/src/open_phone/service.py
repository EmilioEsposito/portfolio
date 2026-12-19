import os
import time

from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv(".env"), override=True)
from typing import Any

import httpx
import logfire
import requests
from fastapi import HTTPException
from sqlalchemy import select

from api.src.contact.models import Contact
from api.src.contact.service import ContactCreate, create_contact, get_contact_by_slug
from api.src.database.database import AsyncSessionFactory
from api.src.google.sheets import get_sheet_as_json

# ---------------------------------------------------------------------------
# TTL-cached contact store (central — used by tools + triggers)
# ---------------------------------------------------------------------------

_CONTACT_CACHE_TTL = 300  # 5 minutes
_contact_cache: list[dict] = []
_cache_ts: float = 0.0


# The AI line's actual phone number (E.164), looked up once via the API and
# cached for the process lifetime. Used by the webhook circular-trigger guard
# and by the AI SMS trigger to tell group messages apart from 1:1s.
_ai_phone_number: str | None = None


async def get_ai_phone_number() -> str | None:
    """Look up the AI phone line's E.164 number, caching at module level.

    Returns None when the API key is missing or the lookup fails — callers
    must treat None as "unknown" and fall back to 1:1 behavior.
    """
    global _ai_phone_number
    if _ai_phone_number is not None:
        return _ai_phone_number

    from api.src.sernia_ai.config import QUO_SERNIA_AI_PHONE_ID

    api_key = os.environ.get("QUO_API_KEY_PORTFOLIO", "")
    if not api_key:
        return None

    try:
        async with httpx.AsyncClient(
            base_url="https://api.openphone.com",
            headers={"Authorization": api_key},
            timeout=15,
        ) as client:
            resp = await client.get(f"/v1/phone-numbers/{QUO_SERNIA_AI_PHONE_ID}")
            resp.raise_for_status()
            data = resp.json().get("data", {})
            # The API returns the E.164 under ``number`` (NOT ``phoneNumber``
            # — that wrong key silently broke this lookup and with it group
            # detection AND the webhook circular-trigger guard until
            # 2026-08-14). Keep ``phoneNumber`` as a defensive fallback.
            phone = data.get("number") or data.get("phoneNumber")
            if phone:
                _ai_phone_number = phone
                logfire.info("cached AI phone number", phone=phone)
                return _ai_phone_number
            logfire.warn(
                "AI phone number lookup returned no number — group SMS "
                "detection and the circular-trigger guard are degraded",
                data_keys=sorted(data.keys()),
            )
    except Exception:
        logfire.exception("failed to look up AI phone number")
    return None


def _openphone_client() -> httpx.AsyncClient:
    """Create a configured AsyncClient for the OpenPhone API.

    Uses a shared rate-limited transport so bursts of parallel reads stay under
    OpenPhone's per-key rate limit (see ``rate_limit.py``).
    """
    from api.src.open_phone.rate_limit import build_rate_limited_transport

    api_key = os.getenv("QUO_API_KEY_PORTFOLIO", "")
    return httpx.AsyncClient(
        base_url="https://api.openphone.com",
        headers={"Authorization": api_key},
        timeout=15,
        transport=build_rate_limited_transport(),
    )


async def get_all_contacts(client: httpx.AsyncClient | None = None) -> list[dict]:
    """Return all OpenPhone contacts, fetching from API at most once per TTL window.

    If *client* is None, a temporary client is created for the request.
    """
    global _contact_cache, _cache_ts

    if _contact_cache and (time.monotonic() - _cache_ts) < _CONTACT_CACHE_TTL:
        return _contact_cache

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
            contacts.extend(data.get("data", []))
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return contacts

    if client is not None:
        all_contacts = await _fetch(client)
    else:
        async with _openphone_client() as c:
            all_contacts = await _fetch(c)

    _contact_cache = all_contacts
    _cache_ts = time.monotonic()
    logfire.info("openphone contact cache refreshed", count=len(all_contacts))
    return all_contacts


def invalidate_contact_cache() -> None:
    """Force a cache refresh on next access (e.g. after contact create/update)."""
    global _cache_ts
    # Not 0: ``time.monotonic()`` counts from boot, so on a machine up for less
    # than the TTL a timestamp of 0 still reads as fresh.
    _cache_ts = float("-inf")


async def find_contacts_by_phone(
    phone: str,
    client: httpx.AsyncClient | None = None,
) -> list[dict]:
    """Look up all OpenPhone contacts matching a phone number (uses cached contact list).

    Multiple contacts can share the same phone number (e.g. an internal and
    external record for the same person).  Returns all matches.
    """
    contacts = await get_all_contacts(client)
    matches: list[dict] = []
    for contact in contacts:
        for pn in contact.get("defaultFields", {}).get("phoneNumbers", []):
            if pn.get("value") == phone:
                matches.append(contact)
                break
    return matches


async def find_contact_by_phone(
    phone: str,
    client: httpx.AsyncClient | None = None,
) -> dict | None:
    """Convenience wrapper — returns the first matching contact or None."""
    matches = await find_contacts_by_phone(phone, client)
    return matches[0] if matches else None


async def send_message(
    message: str,
    to_phone_number: str | list[str],
    from_phone_number: str | None = None,
):
    """
    Send a message to one phone number — or a group text to several — using
    the OpenPhone API. A list of recipients lands in one shared group thread
    (the API's ``to`` array accepts up to 10 numbers).
    """
    if from_phone_number is None:
        sernia_contact = await get_contact_by_slug("sernia")
        from_phone_number = sernia_contact.phone_number

    to_list = [to_phone_number] if isinstance(to_phone_number, str) else list(to_phone_number)
    data = {
        "content": message,
        "from": from_phone_number,
        "to": to_list,
    }
    # Uses the shared OpenPhone client: a generous read timeout (httpx's 5s
    # default made slow sends raise ReadTimeout and fail the caller — e.g. the
    # ClickUp reminder job) plus the process-wide rate-limit throttle. A send
    # is a POST, so a timed-out send is deliberately NOT retried — the message
    # may already have gone out (see rate_limit.py).
    async with _openphone_client() as client:
        response = await client.post("/v1/messages", json=data)
    return response


async def upsert_openphone_contact(contact_create: ContactCreate):
    """
    Create or update a contact in the OpenPhone system.

    This function checks if a contact already exists in the database using the provided
    contact information. If the contact exists, it updates the contact's details.
    If the contact does not exist, it creates a new contact.

    Args:
        contact_create (ContactCreate): The contact information to create or update.

    Returns:
        dict: The response from the OpenPhone API after the upsert operation.
    """
    api_key = os.getenv("QUO_API_KEY_PORTFOLIO")
    headers = {
        "Authorization": api_key,
        "Content-Type": "application/json",
    }

    async with AsyncSessionFactory() as db:
        # first, check if the contact already exists in our database
        # first check via slug if it exists
        if contact_create.slug:
            stmt = select(Contact).where(Contact.slug == contact_create.slug)
            result = await db.execute(stmt)
            contact = result.scalars().first()
        else:
            # check via phone number
            stmt = select(Contact).where(Contact.phone_number == contact_create.phone_number)
            result = await db.execute(stmt)
            contact = result.scalars().first()

        if not contact:
            # create a new contact
            contact = await create_contact(db, contact_create)
        else:
            # update the contact
            for key, value in contact_create.model_dump().items():
                setattr(contact, key, value)
            contact = await db.merge(contact)

        data = {
            "defaultFields": {
                "company": contact.company,
                "emails": [{"name": " Email", "value": contact.email}],
                "firstName": contact.first_name,
                "lastName": contact.last_name,
                "phoneNumbers": [{"name": "Phone", "value": contact.phone_number}],
                "role": contact.role,
            },
            "createdByUserId": "USXAiFJxgv",  # Emilio
            "source": "API-Emilio",
            "externalId": "api"
            + contact_create.phone_number[
                -10:
            ],  # "e" + contact["Phone Number"],   # contact["external_id"]
        }

        # Check if contact already exists in OpenPhone before creating
        external_id = data["externalId"]
        lookup_response = requests.get(
            "https://api.openphone.com/v1/contacts",
            headers=headers,
            params={"externalIds": [external_id]},
        )
        lookup_results = lookup_response.json().get("data", [])

        if lookup_results:
            # Contact exists — update it
            if len(lookup_results) > 1:
                logfire.warn(f"Multiple contacts found for the same externalId: {external_id}")
            contact.openphone_contact_id = lookup_results[0]["id"]
            patch_response = requests.patch(
                f"https://api.openphone.com/v1/contacts/{contact.openphone_contact_id}",
                headers=headers,
                json=data,
            )
            contact.openphone_json = patch_response.json()["data"]
            if patch_response.status_code == 200:
                final_response = patch_response
            else:
                logfire.error(f"Failed to patch contact: {patch_response.json()}")
                final_response = patch_response
        else:
            # Contact doesn't exist — create it
            response = requests.post(
                "https://api.openphone.com/v1/contacts", headers=headers, json=data
            )
            if response.status_code == 201:
                contact.openphone_contact_id = response.json()["data"]["id"]
                contact.openphone_json = response.json()["data"]
                final_response = response
            else:
                logfire.error(f"Failed to create contact: {response.status_code} {response.json()}")
                final_response = response

        # Use merge instead of upsert
        merged_contact = await db.merge(contact)
        await db.commit()
        await db.refresh(merged_contact)

    return final_response


async def get_contacts_by_external_ids(
    external_ids: list[str],
    sources: list[str] | None = None,
    page_token: str | None = None,
):
    """Internal function version without Query dependencies"""
    max_results = 49

    # Build query parameters
    params = {"externalIds": external_ids, "maxResults": max_results}

    if sources:
        params["sources"] = sources
    if page_token:
        params["pageToken"] = page_token

    api_key = os.getenv("QUO_API_KEY_PORTFOLIO")
    if not api_key:
        raise HTTPException(status_code=500, detail="OpenPhone API key not configured")

    headers = {"Authorization": api_key, "Content-Type": "application/json"}

    try:
        response = requests.get(
            "https://api.openphone.com/v1/contacts", headers=headers, params=params
        )
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logfire.error(f"Error fetching contacts: {str(e)}")
        raise


BUILDIUM_EXPORT_ID = "1Gi0Wrkwm-gfCnAxycuTzHMjdebkB5cDt8wwimdYOr_M"
_contacts_sheet_cache: dict[str, Any] = {"data": None, "ts": 0.0}
_CONTACTS_SHEET_CACHE_TTL = 300  # 5 minutes


def get_contacts_sheet_as_json(bypass_cache: bool = False) -> list[dict[str, Any]]:
    now = time.time()
    if (
        not bypass_cache
        and _contacts_sheet_cache["data"] is not None
        and (now - _contacts_sheet_cache["ts"]) < _CONTACTS_SHEET_CACHE_TTL
    ):
        logfire.info("Returning cached contacts sheet data")
        return _contacts_sheet_cache["data"]

    data = get_sheet_as_json(BUILDIUM_EXPORT_ID, sheet_name="OpenPhone")
    _contacts_sheet_cache["data"] = data
    _contacts_sheet_cache["ts"] = now
    return data
