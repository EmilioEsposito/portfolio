"""SMS routing + send for Quo (OpenPhone).

Routing rule: contacts with the configured internal company are sent via the
Sernia AI line; everyone else goes through the shared team line. The callers
require approval before sending external messages.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
import logfire

from sernia_mcp.clients.quo import build_quo_client, find_contact_by_phone, require_current_contacts
from sernia_mcp.config import (
    GROUP_SMS_MAX_RECIPIENTS,
    QUO_INTERNAL_COMPANY,
    QUO_SERNIA_AI_PHONE_ID,
    QUO_SHARED_EXTERNAL_PHONE_ID,
    SMS_MAX_LENGTH,
    SMS_SPLIT_THRESHOLD,
)
from sernia_mcp.core.errors import ExternalServiceError, NotFoundError, ValidationError
from sernia_mcp.core.quo.recipients import get_contact_unit, is_internal_sms_contact
from sernia_mcp.core.types import GroupSmsRouting, SmsResult, SmsRouting


def contact_display_name(contact: dict, phone: str) -> str:
    defaults = contact.get("defaultFields", {})
    first = defaults.get("firstName") or ""
    last = defaults.get("lastName") or ""
    return f"{first} {last}".strip() or phone


@dataclass(frozen=True)
class SmsDirectory:
    """Shared recipient gates. Each caller supplies its contact lookup and phone lines."""

    lookup: Callable[[str], Awaitable[dict | None]]
    internal: Callable[[dict], bool]
    ai_line: str
    team_line: str

    async def _contact(self, phone: str) -> dict:
        contact = await self.lookup(phone)
        if contact is None:
            raise NotFoundError(
                f"{phone} is not a Quo contact. Messages can only be sent to numbers stored in Quo."
            )
        return contact

    async def single(self, phone: str) -> SmsRouting:
        require_current_contacts()
        contact = await self._contact(phone)
        internal = self.internal(contact)
        return SmsRouting(
            contact_id=contact.get("id"),
            unit=get_contact_unit(contact),
            contact_name=contact_display_name(contact, phone),
            is_internal=internal,
            from_phone_id=self.ai_line if internal else self.team_line,
            line_name="Sernia AI" if internal else "Sernia Capital Team",
        )

    async def group(self, phones: list[str]) -> GroupSmsRouting:
        """Validate a single shared thread before requesting any approval."""
        unique_phones = list(dict.fromkeys(phones))
        if len(unique_phones) < 2:
            raise ValidationError(
                "a group SMS needs at least 2 unique recipients; "
                "pass a single phone string for a 1:1 send"
            )
        if len(unique_phones) > GROUP_SMS_MAX_RECIPIENTS:
            raise ValidationError(
                f"group SMS supports at most {GROUP_SMS_MAX_RECIPIENTS} recipients "
                f"per message (got {len(unique_phones)}); split into smaller groups"
            )

        require_current_contacts()
        contacts = [await self._contact(phone) for phone in unique_phones]
        names = [contact_display_name(c, p) for c, p in zip(contacts, unique_phones, strict=True)]
        internal_flags = [self.internal(c) for c in contacts]

        # Unit-isolation gate: block cross-unit tenant groups deterministically.
        units: dict[tuple[str, str], list[str]] = {}
        for contact, name, is_internal in zip(contacts, names, internal_flags, strict=True):
            if is_internal:
                continue
            cu = get_contact_unit(contact)
            if cu is not None:
                units.setdefault(cu, []).append(name)
        if len(units) > 1:
            desc = "; ".join(
                f"{prop} Unit {unit}: {', '.join(unit_names)}"
                for (prop, unit), unit_names in sorted(units.items())
            )
            raise ValidationError(
                "tenants from different units can never share a group thread "
                f"({desc}); send one message per unit instead"
            )

        all_internal = all(internal_flags)

        # Internal/external separation: hard-block mixed groups deterministically.
        if not all_internal and any(internal_flags):
            internal_names = ", ".join(n for n, i in zip(names, internal_flags, strict=True) if i)
            external_names = ", ".join(
                n for n, i in zip(names, internal_flags, strict=True) if not i
            )
            raise ValidationError(
                "internal team members and external contacts can never share a "
                f"group thread (internal: {internal_names}; external: "
                f"{external_names}); send separate messages instead"
            )

        return GroupSmsRouting(
            phones=unique_phones,
            recipient_names=names,
            contact_ids=tuple(c.get("id") for c in contacts),
            units=tuple(get_contact_unit(c) for c in contacts),
            all_internal=all_internal,
            from_phone_id=self.ai_line if all_internal else self.team_line,
            line_name="Sernia AI" if all_internal else "Sernia Capital Team",
        )


def _directory(client: httpx.AsyncClient) -> SmsDirectory:
    return SmsDirectory(
        lambda phone: find_contact_by_phone(phone, client),
        lambda contact: is_internal_sms_contact(contact, QUO_INTERNAL_COMPANY),
        QUO_SERNIA_AI_PHONE_ID,
        QUO_SHARED_EXTERNAL_PHONE_ID,
    )


async def resolve_sms_routing_core(to_phone: str) -> SmsRouting:
    async with build_quo_client() as client:
        return await _directory(client).single(to_phone)


async def resolve_group_sms_routing_core(phones: list[str]) -> GroupSmsRouting:
    async with build_quo_client() as client:
        return await _directory(client).group(phones)


def split_sms(text: str, limit: int = SMS_SPLIT_THRESHOLD) -> list[str]:
    """Split at sentence/newline boundaries when above ``limit``."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        candidate = remaining[:limit]
        split_idx = -1
        for match in re.finditer(r"[.!?]\s", candidate):
            split_idx = match.end()
        if split_idx == -1:
            nl = candidate.rfind("\n")
            if nl > 0:
                split_idx = nl + 1
        if split_idx == -1:
            sp = candidate.rfind(" ")
            if sp > 0:
                split_idx = sp + 1
        if split_idx == -1:
            split_idx = limit
        chunks.append(remaining[:split_idx].rstrip())
        remaining = remaining[split_idx:].lstrip()
    return chunks


@dataclass(frozen=True)
class SmsDelivery:
    """A resolved destination and sender. Created only after the caller's gate."""

    client: httpx.AsyncClient
    recipients: tuple[str, ...]
    from_phone_id: str
    line_name: str
    contact_name: str | None = None
    max_length: int | None = SMS_MAX_LENGTH

    async def quo_send_sms(self, to_phone: str | list[str], message: str) -> SmsResult:
        """Send a reviewed message once, stopping at the first unconfirmed part."""
        recipients = [to_phone] if isinstance(to_phone, str) else to_phone
        if (
            tuple(recipients) != self.recipients
            or not 1 <= len(recipients) <= GROUP_SMS_MAX_RECIPIENTS
        ):
            raise ValidationError("The reviewed SMS recipients changed.")
        if self.max_length is not None and len(message) > self.max_length:
            raise ValidationError(
                f"message is {len(message)} chars, max is {self.max_length}. "
                "Shorten or summarize before sending."
            )
        chunks = split_sms(message)
        for number, chunk in enumerate(chunks, start=1):
            payload = {"content": chunk, "from": self.from_phone_id, "to": recipients}
            part = f"part {number}/{len(chunks)}"
            try:
                response = await self.client.post("/v1/messages", json=payload)
            except httpx.HTTPError as exc:
                raise ExternalServiceError(
                    f"Error sending message: Quo did not confirm {part}. "
                    "Check the thread before sending again."
                ) from exc
            if response.status_code not in (200, 201, 202):
                raise ExternalServiceError(
                    f"Failed to send message (HTTP {response.status_code}) on {part}. "
                    "Check the thread before sending again."
                )
            logfire.info("Quo accepted SMS {part}", part=part, recipients=len(recipients))
        return SmsResult(
            to_phone=", ".join(recipients),
            contact_name=self.contact_name,
            line_name=self.line_name,
            parts_sent=len(chunks),
            message_chars=len(message),
        )


async def send_sms_core(
    to_phone: str,
    message: str,
    *,
    routing: SmsRouting | None = None,
) -> SmsResult:
    """Connector delivery after approval. Re-resolve when no reviewed route was supplied."""
    routing = routing or await resolve_sms_routing_core(to_phone)
    async with build_quo_client() as client:
        return await SmsDelivery(
            client, (to_phone,), routing.from_phone_id, routing.line_name, routing.contact_name
        ).quo_send_sms(to_phone, message)


async def send_group_sms_core(
    phones: list[str],
    message: str,
    *,
    routing: GroupSmsRouting | None = None,
) -> SmsResult:
    """A reviewed group is a single shared thread on every part of the text."""
    routing = routing or await resolve_group_sms_routing_core(phones)
    async with build_quo_client() as client:
        return await SmsDelivery(
            client,
            tuple(routing.phones),
            routing.from_phone_id,
            routing.line_name,
            ", ".join(routing.recipient_names),
        ).quo_send_sms(list(dict.fromkeys(phones)), message)
