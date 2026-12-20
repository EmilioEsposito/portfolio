"""Quo contact fields used to keep group recipients in the same unit."""

from sernia_mcp.core.errors import ValidationError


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
