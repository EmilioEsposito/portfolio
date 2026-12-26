"""Classify only bare mailboxes that identify exactly one delivery address."""

from __future__ import annotations

import re

from sernia_mcp.core.errors import ValidationError

# Gmail receives a comma-joined To header. Keep each entry to a single ASCII
# dot-atom and a DNS domain. No display names, address lists or header syntax.
_ATOM = re.compile(r"[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+")
_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")


def _mailbox_domain(address: str) -> str | None:
    if not isinstance(address, str) or len(address) > 254:
        return None
    local, _, domain = address.partition("@")
    if (
        len(local) > 64
        or "=?" in local
        or not all(_ATOM.fullmatch(part) for part in local.split("."))
    ):
        return None
    if "." not in domain or not all(_LABEL.fullmatch(part) for part in domain.split(".")):
        return None
    return domain.lower()


def validate_recipients(to: list[str]) -> None:
    """Reject invalid recipients before presentation or delivery."""
    if (
        not isinstance(to, list)
        or not to
        or any(_mailbox_domain(address) is None for address in to)
    ):
        raise ValidationError("Use one bare email address per recipient.")


def all_internal_emails(to: list[str], domain: str) -> bool:
    """Every recipient must be a valid mailbox at the exact configured domain."""
    return (
        isinstance(to, list)
        and bool(to and domain)
        and all(_mailbox_domain(address) == domain.lower() for address in to)
    )
