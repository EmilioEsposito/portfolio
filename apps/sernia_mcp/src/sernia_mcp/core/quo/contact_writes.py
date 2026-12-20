"""Quo contact requests shared by Sernia AI and the private connector."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, ConfigDict, Field

from sernia_mcp.clients.quo import build_quo_client, invalidate_contact_cache
from sernia_mcp.config import QUO_INTERNAL_COMPANY
from sernia_mcp.core.errors import ExternalServiceError, ValidationError

# Quo's Tags multi-select custom field. Both clients use this mapping.
_CF_KEY_TAGS = "6827a195fe60ba0130f30b92"


class PhoneNumber(BaseModel):
    """A phone number entry on a Quo contact."""

    name: str = Field(
        default="Phone Number", description='Label, e.g. "Phone Number", "Work", "mobile".'
    )
    value: str = Field(description="Phone number in E.164 format, e.g. +14125551234.")


class Email(BaseModel):
    """An email entry on a Quo contact."""

    name: str = Field(default="Email", description='Label, e.g. "Email", "Work".')
    value: str = Field(description="Email address.")


class CustomField(BaseModel):
    """A custom field entry. Use getContactCustomFields_v1 to look up keys."""

    key: str = Field(description="The 24-char hex custom field key.")
    value: str | list[str] | None = Field(
        description="Value — string for text/date fields, list of strings for multi-select (e.g. Tags)."
    )


def _build_custom_fields(
    tags: list[str] | None,
    custom_fields: list[CustomField | dict] | None,
) -> list[dict]:
    """Merge first-class tag param with raw custom fields list."""
    cf_map: dict[str, dict] = {}
    if custom_fields:
        for cf in custom_fields:
            d = cf.model_dump() if isinstance(cf, CustomField) else cf
            cf_map[d["key"]] = d
    if tags is not None:
        cf_map[_CF_KEY_TAGS] = {"key": _CF_KEY_TAGS, "value": tags}
    return list(cf_map.values())


def _build_contact_payload(
    *,
    first_name: str | None = None,
    last_name: str | None = None,
    company: str | None = None,
    role: str | None = None,
    phone_numbers: list[PhoneNumber | dict] | None = None,
    emails: list[Email | dict] | None = None,
    tags: list[str] | None = None,
    custom_fields: list[CustomField | dict] | None = None,
    existing: dict | None = None,
) -> dict:
    """Build an API payload for create or update.

    For create (existing=None): builds from scratch.
    For update (existing=contact dict): merges only provided fields.
    """
    if existing:
        merged = json.loads(json.dumps(existing))  # deep copy
    else:
        merged = {"defaultFields": {}, "customFields": []}

    df = merged.setdefault("defaultFields", {})

    # Scalar defaultFields — set if provided (or always for create)
    for field_name, value in [
        ("firstName", first_name),
        ("lastName", last_name),
        ("company", company),
        ("role", role),
    ]:
        if value is not None:
            df[field_name] = value

    # List defaultFields — replace when provided
    if phone_numbers is not None:
        df["phoneNumbers"] = [
            pn.model_dump() if isinstance(pn, PhoneNumber) else pn for pn in phone_numbers
        ]
    if emails is not None:
        df["emails"] = [em.model_dump() if isinstance(em, Email) else em for em in emails]

    # Custom fields — merge by key
    new_cfs = _build_custom_fields(tags, custom_fields)
    if new_cfs:
        existing_cf = {cf["key"]: cf for cf in merged.get("customFields", [])}
        for cf in new_cfs:
            existing_cf[cf["key"]] = cf
        merged["customFields"] = list(existing_cf.values())

    return {
        "defaultFields": merged["defaultFields"],
        "customFields": merged.get("customFields", []),
    }


class NewContact(BaseModel):
    """The exact contact presented for review, with no caller-supplied approval flag."""

    model_config = ConfigDict(extra="forbid")
    first_name: str
    last_name: str
    company: str | None = None
    role: str | None = None
    phone_numbers: list[PhoneNumber] | None = None
    emails: list[Email] | None = None
    tags: list[str] | None = None
    custom_fields: list[CustomField] | None = None

    def needs_review(self, internal_company: str) -> bool:
        # Inbound SMS accepts case and whitespace variants, and ANY internal
        # match on a shared number. Never infer trust from another contact.
        def normalized(value: str) -> str:
            return " ".join(unicodedata.normalize("NFKC", value).casefold().split())

        company = normalized(self.company or "")
        return bool(company) and company in {
            normalized(internal_company),
            normalized(QUO_INTERNAL_COMPANY),
            "sernia capital llc",
        }


@dataclass(frozen=True)
class ContactWrites:
    client: httpx.AsyncClient
    invalidate: Callable[[], None]
    internal_company: str
    approved: bool
    error: Callable[[httpx.Response], str]

    async def quo_create_contact(self, contact: NewContact) -> str:
        """Create the reviewed contact or an ordinary external contact."""
        if contact.needs_review(self.internal_company) and not self.approved:
            raise ValidationError("Creating an internal contact requires approval.")
        payload = _build_contact_payload(**contact.model_dump())
        response = await self.client.post("/v1/contacts", json=payload)
        if response.status_code not in (200, 201):
            return self.error(response)
        self.invalidate()
        created = response.json().get("data", {})
        return (
            f"Contact created: {contact.first_name} {contact.last_name} "
            f"(id: {created.get('id', '?')})"
        )


def _provider_error(response: httpx.Response) -> str:
    raise ExternalServiceError(f"Quo API HTTP {response.status_code}: {response.text[:300]}")


async def create_contact_core(
    first_name: str, last_name: str, *, approved: bool = False, **fields: object
) -> str:
    """Connector adapter. Only the app-only confirmation sets approved."""
    contact = NewContact(first_name=first_name, last_name=last_name, **fields)
    async with build_quo_client() as client:
        writer = ContactWrites(
            client, invalidate_contact_cache, QUO_INTERNAL_COMPANY, approved, _provider_error
        )
        try:
            return await writer.quo_create_contact(contact)
        except httpx.HTTPError as exc:
            raise ExternalServiceError(f"Quo API error: {exc}") from exc
