"""MCP tool wrappers — thin adapters over ``core/`` functions.

Importing this package registers all tools on the global ``mcp`` instance.
The ``server`` module triggers this import after constructing ``mcp``.
"""

from sernia_mcp.tools import (  # noqa: F401
    clickup,
    context,
    google,
    playbooks,
    quo,
    rental_listings,
    showing_bookings,
    templated_messages,
)
