"""Read tools shared by the team agent and authenticated MCP clients.

The caller binds its own data source before registration. No identity, access
token or database connection is an argument in a tool schema.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sernia_mcp.core.message_templates import MessageTemplate, list_templates


@dataclass(frozen=True)
class ListingReads:
    listings: Callable[[], Awaitable[dict[str, Any] | str]]
    ad: Callable[[str], Awaitable[tuple[dict[str, Any], dict[str, Any]] | str]]
    history: Callable[[str | None, int], Awaitable[list[dict[str, Any]]]]

    async def rental_listings_read(self) -> str:
        """Read all listings and the showing rules."""
        data = await self.listings()
        if isinstance(data, str):
            return data
        if not data["listings"]:
            return (
                "No rental listings are on file yet. The lead agent has no listings and hands "
                "every lead to a person. Add one with rental_listing_update(create=True).\n"
                f"Showing rules: {json.dumps(data['showing_rules'])}"
            )
        return json.dumps(data, indent=2, ensure_ascii=False)

    async def rental_listing_zillow_ad_read(self, unit: str) -> str:
        """Read a unit's live ad alongside its saved listing."""
        result = await self.ad(unit)
        if isinstance(result, str):
            return result
        ad, listing = result
        return json.dumps({"ad": ad, "on_file": listing}, indent=2, ensure_ascii=False)

    async def rental_listing_history(self, unit: str | None = None, limit: int = 10) -> str:
        """Read saved changes to listings or showing rules."""
        changes = await self.history(unit, max(1, min(limit, 50)))
        if not changes:
            return f"No saved changes{f' for {unit}' if unit else ''}."
        entries = []
        for change in changes:
            where = f" via {change['source']}" if change.get("source") else ""
            snapshot = json.dumps(change["snapshot"], ensure_ascii=False)
            entries.append(
                f"{change['changed_at']}, {change['subject']}, by {change['changed_by']}{where}\n"
                f"{snapshot}"
            )
        return "\n\n".join(entries)


@dataclass(frozen=True)
class ShowingReads:
    read: Callable[[str | None, str | None], Awaitable[dict[str, Any] | str]]

    async def showings_read(
        self, unit: str | None = None, zillow_thread_id: str | None = None
    ) -> str:
        """Read tour times, links and bookings. Reading a thread may issue its link token."""
        document = await self.read(unit, zillow_thread_id)
        if isinstance(document, str):
            return document
        return json.dumps(document, indent=2, ensure_ascii=False)


async def list_message_templates() -> tuple[MessageTemplate, ...]:
    """List fixed external SMS/email templates approved for sends without HITL.

    Includes exact wording and usage for lease-end USPS forwarding reminders.
    Use send_templated_message after reading this catalog.
    """
    return list_templates()
