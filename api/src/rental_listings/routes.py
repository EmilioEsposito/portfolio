"""HTTP endpoints for rental listings, used by the edit screen and other services.

Signed-in Sernia users only, the same as the Sernia admin settings. A
person's own edit here is saved without an approval step: the approval the
general agent's tools ask for exists because an agent may be acting on what a
stranger wrote, and here the person is the one typing. The checks in
``checks.py`` still apply to every save, and every save is recorded in the
history with the person's name.

A write may send ``based_on``: the listing (or the rules) as the caller last read
it. If what is on file has changed since, nothing is saved and the answer is
409, so an edit made from a stale screen cannot undo someone else's change.

A listing saved with an off-market date cancels the unit's showings booked
from that date and texts the people booked
(``showing_bookings.cancelling``). When that would cancel at least one
showing, the save is refused with 409 ``cancels_showings`` and the counts
(``showings``, ``people``, ``people_texted``) unless the body carries the
counts the person agreed to (``confirm_cancellations: {showings, people,
people_texted}``). The route counts again under the booking lock and saves
only when they match; otherwise it answers 409 ``cancels_showings`` again
with the new counts, and the edit screen asks again. A bare ``true`` is
refused the same way. With nothing booked it is saved as before.

A write with ``?dry_run=true`` runs every check and answers as it would, but
saves nothing. Nothing calls it at present: the Sernia MCP service used it
before an approval card, and now saves at once.

The standalone MCP and browser call the HTTP routes. The embedded MCP
calls the same handlers through ``sernia_mcp_host.operations``, which checks
the OAuth token before passing a ``Caller`` to each write.

Two kinds of caller (``rental_listing_caller``):

- A browser session of a Sernia user, from the edit screen.
- The Sernia MCP service, acting for a signed-in Sernia user with the Clerk
  OAuth access token that user gave it. Only a token issued to the MCP
  service's own OAuth client (``SERNIA_MCP_CLERK_OAUTH_CLIENT_ID``) is
  accepted, and the user's email is checked the same way. Changes are
  recorded with the source "Sernia MCP". The MCP service saves a change at
  once, with no approval step of its own, so these routes' checks and the
  history are what stand behind a change made there.
"""

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from clerk_backend_api import User
from clerk_backend_api.security.types import TokenPrefix
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.exc import IntegrityError

from api.src.database.database import DBSession
from api.src.rental_listings import service, zillow_ad
from api.src.rental_listings.checks import RentalDataInvalid, listing_problems, rules_problems
from api.src.rental_listings.schema import Change, RentalListing, ShowingRules
from api.src.rental_listings.zillow_ad import ZillowAd
from api.src.showing_bookings import cancelling
from api.src.utils.clerk import verify_serniacapital_oauth_user, verify_serniacapital_user

# Recorded as the source of every change, by who made the call.
SOURCE = "rental listings screen"
MCP_SOURCE = "Sernia MCP"
# The Clerk OAuth client the Sernia MCP service signs users in with.
MCP_CLIENT_ID_ENV = "SERNIA_MCP_CLERK_OAUTH_CLIENT_ID"


@dataclass(frozen=True)
class Caller:
    user: User
    source: str


async def rental_listing_caller(request: Request) -> Caller:
    """Who is calling, and so what to record as the change's source."""
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ").strip() if header.startswith("Bearer ") else ""
    if token.startswith(TokenPrefix.OAUTH_TOKEN_PREFIX.value):
        client_id = os.environ.get(MCP_CLIENT_ID_ENV, "").strip()
        user = await verify_serniacapital_oauth_user(request, client_id=client_id)
        return Caller(user=user, source=MCP_SOURCE)
    return Caller(user=await verify_serniacapital_user(request), source=SOURCE)


router = APIRouter(
    prefix="/rental-listings",
    tags=["rental-listings"],
    dependencies=[Depends(rental_listing_caller)],
)

SerniaCaller = Annotated[Caller, Depends(rental_listing_caller)]
HistoryLimit = Annotated[int, Query(ge=1, le=200)]
DryRun = Annotated[
    bool, Query(description="Run every check and answer as a save would, but save nothing.")
]


class RentalData(BaseModel):
    listings: list[RentalListing]
    showing_rules: ShowingRules


class ListingSave(BaseModel):
    model_config = ConfigDict(extra="forbid")

    listing: RentalListing
    # The listing as the caller last read it. Leave out to save regardless.
    based_on: RentalListing | None = None
    # Only the off-market switch in the editor opts in, never routine edits.
    archive_leads: StrictBool = False
    # What the person agreed an off-market date cancels: the counts from the
    # 409 ``cancels_showings`` they were shown. Saved only if they still hold.
    confirm_cancellations: cancelling.OffMarketEffect | bool | None = None


class RulesSave(BaseModel):
    model_config = ConfigDict(extra="forbid")

    showing_rules: ShowingRules
    based_on: ShowingRules | None = None


def _person(user: User) -> str:
    """The name recorded as ``changed_by``, with the email so two people cannot blur."""
    name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    email = next(
        (
            address.email_address
            for address in user.email_addresses or []
            if address.email_address.endswith("@serniacapital.com")
            and (verification := getattr(address, "verification", None))
            and verification.status == "verified"
        ),
        None,
    )
    if name and email:
        return f"{name} <{email}>"
    return name or email or user.id


def _refused(error: RentalDataInvalid) -> HTTPException:
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail={"message": "Not saved.", "problems": error.problems},
    )


def _changed_since() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "message": "Not saved.",
            "problems": ["Someone changed this after you loaded it. Reload and try again."],
        },
    )


def _already_listed(name: str) -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={"message": "Not saved.", "problems": [f"Unit {name!r} already has a listing."]},
    )


def _broken_on_file(error: RentalDataInvalid) -> HTTPException:
    """Only a hand edit in the database can store data that fails its checks."""
    return HTTPException(
        status.HTTP_409_CONFLICT,
        detail={"message": "What is on file fails its checks.", "problems": error.problems},
    )


async def _hold_bookings(session: DBSession, body: ListingSave) -> None:
    """With an off-market date, take the shared booking lock first, before the
    listing's lock, and hold it to the end of the request's transaction: the
    count the person confirms is then the one the save cancels."""
    await cancelling.lock_bookings(session)


async def _check_cancellations(session: DBSession, body: ListingSave) -> None:
    """Refuse an off-market date that cancels showings unless the person agreed to
    exactly what it cancels now. The caller holds the booking lock."""
    if body.listing.off_market_on is None:
        return
    effect = await cancelling.off_market_effect(
        session, body.listing.unit, body.listing.off_market_on
    )
    if not effect.showings:
        return
    agreed = body.confirm_cancellations
    if isinstance(agreed, cancelling.OffMarketEffect) and agreed == effect:
        return
    changed = "The bookings changed since you were asked. " if agreed else ""
    raise HTTPException(
        status.HTTP_409_CONFLICT,
        detail={
            "code": "cancels_showings",
            "message": f"Not saved. {changed}{effect.sentence()} Confirm to save.",
            "problems": [],
            **effect.model_dump(exclude_defaults=True),
        },
    )


async def _checked_only(session: DBSession, listing: RentalListing) -> RentalListing:
    """A dry run's answer: the listing as it would be saved, or 422. Saves nothing."""
    if problems := listing_problems(listing):
        raise _refused(RentalDataInvalid(problems))
    await session.rollback()  # releases the lock
    return listing


async def _saved_listing(session: DBSession, name: str) -> RentalListing:
    listing = await service.read_listing(session, name)
    assert listing is not None  # just saved
    return listing


@router.get("", response_model=RentalData)
async def read_rental_data(session: DBSession) -> RentalData:
    """Every listing, by unit, and the showing rules."""
    try:
        return RentalData(
            listings=await service.read_listings(session),
            showing_rules=await service.read_showing_rules(session),
        )
    except RentalDataInvalid as error:
        raise _broken_on_file(error) from error


@router.post("/listings", response_model=RentalListing, status_code=status.HTTP_201_CREATED)
async def create_listing(
    body: ListingSave, caller: SerniaCaller, session: DBSession, dry_run: DryRun = False
) -> RentalListing:
    """Add a unit's listing. Refused with 409 if that unit (in any case) has one."""
    name = body.listing.unit
    await _hold_bookings(session, body)
    try:
        # Locks the unit name, listed or not, until the save commits.
        existing = await service.read_listing(session, name, lock=True)
    except RentalDataInvalid as error:
        raise _broken_on_file(error) from error
    if existing is not None:
        raise _already_listed(name)
    await _check_cancellations(session, body)
    if dry_run:
        return await _checked_only(session, body.listing)
    try:
        await service.save_listing(
            session, body.listing, changed_by=_person(caller.user), source=caller.source
        )
    except RentalDataInvalid as error:
        raise _refused(error) from error
    except IntegrityError as error:
        # The unique index on lower(unit), for a writer that did not take the lock.
        await session.rollback()
        raise _already_listed(name) from error
    return await _saved_listing(session, name)


# ``path`` so a unit named like "12/14" can be edited: its slash arrives decoded.
@router.put("/listings/{name:path}", response_model=RentalListing)
async def update_listing(
    name: str,
    body: ListingSave,
    caller: SerniaCaller,
    session: DBSession,
    dry_run: DryRun = False,
) -> RentalListing:
    """Replace a listing. The unit may change case but not spelling: it is not renamed."""
    if body.listing.unit.strip().casefold() != name.strip().casefold():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "Not saved.",
                "problems": [f"The unit in the body is {body.listing.unit!r}, not {name!r}."],
            },
        )
    await _hold_bookings(session, body)
    try:
        current = await service.read_listing(session, name, lock=True)
    except RentalDataInvalid as error:
        raise _broken_on_file(error) from error
    if current is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"No listing for unit {name!r}.")
    if body.based_on is not None and current != body.based_on:
        raise _changed_since()
    await _check_cancellations(session, body)
    if dry_run:
        return await _checked_only(session, body.listing)
    try:
        if body.archive_leads and body.listing.off_market_on is not None:
            from api.src.zillow_leads.inbox import archive_listing_leads

            rules = await service.read_showing_rules(session)
            now = datetime.now(UTC)
            today = now.astimezone(ZoneInfo(rules.timezone)).date()
            if body.listing.off_market_on <= today and (
                current.off_market_on is None or current.off_market_on > today
            ):
                await archive_listing_leads(session, current.unit, now)
        await service.save_listing(
            session, body.listing, changed_by=_person(caller.user), source=caller.source
        )
    except RentalDataInvalid as error:
        raise _refused(error) from error
    return await _saved_listing(session, body.listing.unit)


@router.put("/showing-rules", response_model=ShowingRules)
async def update_showing_rules(
    body: RulesSave, caller: SerniaCaller, session: DBSession, dry_run: DryRun = False
) -> ShowingRules:
    """Replace the showing rules that apply to every unit."""
    try:
        # Locked until the save commits, so the comparison still holds when it happens.
        current = await service.read_showing_rules(session, lock=True)
    except RentalDataInvalid as error:
        if body.based_on is not None:
            raise _broken_on_file(error) from error
        current = None  # rules broken on file may be replaced without based_on
    if body.based_on is not None and current != body.based_on:
        raise _changed_since()
    if dry_run:
        if problems := rules_problems(body.showing_rules):
            raise _refused(RentalDataInvalid(problems))
        await session.rollback()  # releases the lock
        return body.showing_rules
    try:
        await service.save_showing_rules(
            session, body.showing_rules, changed_by=_person(caller.user), source=caller.source
        )
    except RentalDataInvalid as error:
        raise _refused(error) from error
    return await service.read_showing_rules(session)


# A unit's name may hold a slash, so it comes last in the path.
@router.get("/zillow-ad/{name:path}", response_model=ZillowAd)
async def read_zillow_ad(name: str, session: DBSession) -> ZillowAd:
    """What the unit's live Zillow ad says, fetched from its public link now. Saves nothing.

    424 with the reason when the page cannot be read (refused, no such page,
    changed): the caller asks the person for the ad text instead. Not 502,
    which Cloudflare replaces with its own page, losing the reason.
    """
    try:
        listing = await service.read_listing(session, name)
    except RentalDataInvalid as error:
        raise _broken_on_file(error) from error
    if listing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"No listing for unit {name!r}.")
    await session.rollback()  # no transaction held open while Zillow answers
    try:
        return await zillow_ad.read_ad(listing)
    except zillow_ad.ZillowAdUnavailable as error:
        raise HTTPException(
            status.HTTP_424_FAILED_DEPENDENCY,
            detail={"message": "Could not read the Zillow ad.", "problems": [str(error)]},
        ) from error


@router.get("/history", response_model=list[Change])
async def read_history(
    session: DBSession,
    subject: Annotated[
        str | None,
        Query(description='A unit\'s name, or "showing_rules". Leave out for everything.'),
    ] = None,
    limit: HistoryLimit = 50,
) -> list[Change]:
    """Saved changes, newest first, each with the whole listing or rules as they read after it."""
    return await service.read_history(session, subject, limit=limit)
