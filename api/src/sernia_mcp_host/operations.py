"""Database operations for the Sernia MCP when it runs inside FastAPI.

Call the same typed Python handlers as the standalone client's API routes.
Without HTTP, FastAPI does not run dependencies, request validation or error
translation for us. Supply those here, including the OAuth-only check on
*every* call, even the second half of an approval.
"""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, Never

import logfire
from clerk_backend_api import User
from clerk_backend_api.security.types import TokenPrefix
from fastapi import HTTPException, Request
from pydantic import TypeAdapter, ValidationError
from sernia_mcp.core import rental_listings as listings
from sernia_mcp.core import showing_bookings as showings
from sernia_mcp.core.errors import ExternalServiceError

from api.src.database.database import session_context
from api.src.rental_listings import routes as rental
from api.src.showing_bookings import mcp_routes as booking_routes
from api.src.showing_bookings import routes as team

_HISTORY_LIMIT = TypeAdapter(rental.HistoryLimit)


@asynccontextmanager
async def _caller(token: str, reject: Callable[[int, Any], Never]) -> AsyncIterator[User]:
    """Use only the upstream Clerk access token from FastMCP.

    Clerk's authenticate_request reads a request header. Never pass it the MCP
    transport's own Authorization header, cookies or a browser session.
    """
    if not token.startswith(TokenPrefix.OAUTH_TOKEN_PREFIX.value):
        reject(401, None)
    try:
        request = Request(
            {"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode("ascii"))]}
        )
        yield await booking_routes.mcp_user(request)
    except HTTPException as error:
        reject(error.status_code, error.detail)
    except ValidationError as error:
        reject(422, error.errors(include_input=False, include_context=False, include_url=False))
    except Exception as error:
        # Keep the same boundary as an unhandled API error over HTTP. No
        # exception details (credentials, SQL, etc.) in a model-visible tool error.
        logfire.error("MCP database operation failed ({kind})", kind=type(error).__name__)
        raise ExternalServiceError("The API could not complete this operation.") from None


class _Operations:
    """Stateless. Caller identity and sessions are scoped to one operation."""

    async def read_rental_data(self, token: str) -> dict[str, Any]:
        async with _caller(token, listings.raise_api_error), session_context() as session:
            data = await rental.read_rental_data(session)
            return data.model_dump(mode="json")

    async def read_zillow_ad(self, token: str, unit: str) -> dict[str, Any]:
        async with _caller(token, listings.raise_api_error), session_context() as session:
            ad = await rental.read_zillow_ad(unit, session)
            return ad.model_dump(mode="json")

    async def read_history(
        self, token: str, subject: str | None, limit: int
    ) -> list[dict[str, Any]]:
        async with _caller(token, listings.raise_api_error):
            checked_limit = _HISTORY_LIMIT.validate_python(limit)
            async with session_context() as session:
                changes = await rental.read_history(session, subject, checked_limit)
                return [change.model_dump(mode="json") for change in changes]

    async def save_listing(self, token: str, plan: listings.ListingPlan) -> dict[str, Any]:
        async with _caller(token, listings.raise_api_error) as user:
            caller = rental.Caller(user, rental.MCP_SOURCE)
            # The team editor alone can supply archive_leads or confirm_cancellations.
            body = rental.ListingSave.model_validate(
                {"listing": plan.listing, "based_on": plan.based_on}
            )
            async with session_context() as session:
                if body.based_on is None:
                    saved = await rental.create_listing(body, caller, session)
                else:
                    saved = await rental.update_listing(body.based_on.unit, body, caller, session)
                return saved.model_dump(mode="json")

    async def save_rules(self, token: str, plan: listings.RulesPlan) -> dict[str, Any]:
        async with _caller(token, listings.raise_api_error) as user:
            caller = rental.Caller(user, rental.MCP_SOURCE)
            body = rental.RulesSave.model_validate(
                {"showing_rules": plan.rules, "based_on": plan.based_on}
            )
            async with session_context() as session:
                saved = await rental.update_showing_rules(body, caller, session)
                return saved.model_dump(mode="json")

    async def read_showings(
        self, token: str, unit: str | None, zillow_thread_id: str | None
    ) -> dict[str, Any]:
        async with _caller(token, showings.raise_api_error) as user:
            return await booking_routes.read_showings(user, team.clock(), unit, zillow_thread_id)

    async def preview_booking(self, token: str, booking: dict[str, Any]) -> str:
        async with _caller(token, showings.raise_api_error) as user:
            body = booking_routes.BookingRequest.model_validate(booking)
            preview = await booking_routes.preview_booking(body, user, team.clock())
            return preview.effect

    async def book(self, token: str, booking: dict[str, Any], effect: str) -> str:
        async with _caller(token, showings.raise_api_error) as user:
            body = booking_routes.Booking.model_validate({**booking, "effect": effect})
            booked = await booking_routes.book(body, user, team.clock(), team.text_sender())
            return booked.result

    async def preview_cancellation(
        self, token: str, showing_id: int, attendee_id: int | None
    ) -> str:
        async with _caller(token, showings.raise_api_error) as user:
            body = booking_routes.CancellationRequest(
                showing_id=showing_id, attendee_id=attendee_id
            )
            preview = await booking_routes.preview_cancellation(body, user, team.clock())
            return preview.effect

    async def cancel(
        self, token: str, showing_id: int, attendee_id: int | None, effect: str
    ) -> str:
        async with _caller(token, showings.raise_api_error) as user:
            body = booking_routes.Cancellation(
                showing_id=showing_id, attendee_id=attendee_id, effect=effect
            )
            cancelled = await booking_routes.cancel(body, user, team.clock(), team.text_sender())
            return cancelled.result


def install_operations() -> Callable[[], None]:
    """Select the in-process implementation at startup. Return a teardown hook."""
    previous = listings.operations, showings.operations
    operations = _Operations()
    listings.operations = operations
    showings.operations = operations

    def restore() -> None:
        listings.operations, showings.operations = previous

    return restore
