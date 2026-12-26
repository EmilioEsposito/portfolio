"""Quo contact fields shared by recipient checks and contact writers."""

import re
import unicodedata

from sernia_mcp.config import QUO_INTERNAL_COMPANY
from sernia_mcp.core.errors import ValidationError


def _normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def company_needs_review(company: str | None, internal_company: str) -> bool:
    """Reserve every spelling of a team company, even on a new Lead."""
    name = _normalized(company or "")
    return bool(name) and name in {
        _normalized(internal_company),
        _normalized(QUO_INTERNAL_COMPANY),
        "sernia capital llc",
    }


def sms_contact(phone: str, matches: list[dict]) -> dict | None:
    """Never infer team membership from API result order.

    Preserve the existing reviewed path for multiple ordinary external
    records. A single team marker on a shared number requires resolution
    in Quo before it can receive team messages or issue commands.
    """
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
        raise ValidationError("Use one phone number in E.164 format per recipient.")
    if len(matches) > 1 and any(
        company_needs_review((c.get("defaultFields") or {}).get("company"), QUO_INTERNAL_COMPANY)
        for c in matches
    ):
        raise ValidationError(
            f"Multiple Quo contacts share {phone}, including a team company. "
            "Resolve the duplicate in Quo first."
        )
    return matches[0] if matches else None


def is_internal_sms_contact(contact: dict, internal_company: str, *, inbound: bool = False) -> bool:
    """Lead records never confer team access. Preserve each direction's company check."""
    fields = contact.get("defaultFields") or {}
    if _normalized(fields.get("role") or "") == "lead":
        return False
    company = fields.get("company") or ""
    if inbound:
        return company.strip().lower() == internal_company.lower()
    return bool(company) and company == internal_company


def get_contact_unit(contact: dict) -> tuple[str, str] | None:
    """Extract (property, unit) from a Quo contact's custom fields.

    Returns None if either field is missing (non-tenant contact).
    """
    fields: dict[str, str] = {}
    for field in contact.get("customFields") or []:
        name = field.get("name")
        if name not in ("Property", "Unit #"):
            continue
        value = field.get("value")
        if value is None:
            continue
        if type(value) not in (str, int):
            raise ValidationError(
                "Check the Property and Unit # fields in Quo before grouping contacts."
            )
        text = str(value).strip()
        if name in fields and text != fields[name]:
            raise ValidationError("Resolve conflicting Property or Unit # fields in Quo first.")
        fields[name] = text
    if fields.get("Property") and fields.get("Unit #"):
        return fields["Property"], fields["Unit #"]
    return None
