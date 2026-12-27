"""What the Zillow lead agent's case knows from the booking service. Behind a switch.

``zillow_leads.handle`` asks ``tour_source_for_lead_agent`` which source to
use for each lead. Only when the setting ``lead_agent_uses_open_times`` is on
is it ``BookingTourSource``; otherwise, and whenever the setting cannot be
read, it is the lead agent's own source (``NoTours``), and the case is
exactly what it was before any of this existed.

``BookingTourSource`` answers the ``zillow_leads.tours.TourSource`` interface:

- ``open_times``: each unit's own open times (as a new showing or by joining
  one), each a ``TourSlot`` with its unit. The case lists them by unit. No
  host's name: ``TourSlot.agent`` stays empty.
- ``booked``: the showings already booked that have room, by unit.

Both leave out a unit the lead agent may not book now (``settings.unit_open``: in
live mode, one that is not live).

Only times that pass the lead agent's own fixed rules (``within_showing_rules``:
its 24-hour floor, the window, blackout dates) are passed on, joins included.
``tours_for_case`` filters open times by the same rules again but not booked
tours, so a join two hours away, which the booking page may offer under a
shorter notice, must be left out here. The booking page's offers are unchanged.

With the booking source in use, ``lead_booking_for`` adds what is particular
to the lead's thread:

- ``booking_links``: each unit's booking page with the thread's own token
  (``zillow_leads.lead_links``), ``<public base URL>/showings/<unit>?t=<token>``.
  A booking made through it is tied to the thread (``bookings.book``). Only for a
  page that would answer (``_page_answers``); other units receive no booking link.
- ``own_showings``: the thread's own upcoming showings, booked or cancelled,
  from the attendee rows tied to it. Unit, start, and whether it is still
  booked or who cancelled it; nothing about the host or anyone else booked.
  A booked one also says whether the lead's details are in: not yet when it
  is still the provisional place a reply booked (source ``lead_agent``, no
  consent to texts), the one place the link's "add your details" page can
  complete (``lead_details``); in otherwise.
"""

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import logfire
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.database.database import AsyncSessionFactory
from api.src.showing_bookings import bookings
from api.src.showing_bookings.models import Showing, ShowingAttendee
from api.src.showing_bookings.open_times import open_times
from api.src.showing_bookings.settings import (
    ShowingBookingSettings,
    current_environment,
    public_booking_on,
    read_settings,
    unit_open,
)
from api.src.zillow_leads import lead_links
from api.src.zillow_leads.case import (
    BookedTour,
    ListingData,
    OwnShowing,
    TourSlot,
    within_showing_rules,
)
from api.src.zillow_leads.tours import Tours, TourSource


class BookingTourSource:
    """Each unit's open times and joinable showings from the booking service."""

    async def tours(self, listing_data: ListingData, now: datetime) -> Tours:
        today = now.astimezone(ZoneInfo(listing_data.timezone)).date()
        async with AsyncSessionFactory() as session:
            settings = await read_settings(session)
        units = [
            listing.unit
            for listing in listing_data.listings
            if (listing.rented_on is None or listing.rented_on > today)
            and unit_open(settings, listing.unit)
        ]
        if not units:
            return Tours()
        found = await open_times(now=now, units=units)

        slots: list[TourSlot] = []
        booked: list[BookedTour] = []
        for unit in found.units:
            for offer in unit.offers:
                if not within_showing_rules(offer.start, listing_data, now):
                    continue
                slots.append(
                    TourSlot(
                        start=offer.start,
                        unit=unit.unit,
                        meeting=offer.meeting,
                        also_available=offer.also_available,
                        automatic=offer.automatic,
                    )
                )
                if offer.kind == "join":
                    booked.append(BookedTour(unit=unit.unit, start=offer.start))
        return Tours(
            open_times=sorted(slots, key=lambda slot: (slot.start, slot.unit or "")),
            booked=sorted(booked, key=lambda tour: (tour.start, tour.unit)),
        )


BOOKING_TOUR_SOURCE = BookingTourSource()


async def tour_source_for_lead_agent(fallback: TourSource) -> TourSource:
    """``BookingTourSource`` when the switch is on; ``fallback`` when it is off or unreadable."""
    try:
        async with AsyncSessionFactory() as session:
            settings = await read_settings(session)
    except Exception:
        logfire.warn("zillow lead: booking settings unreadable, no open times offered")
        return fallback
    return BOOKING_TOUR_SOURCE if settings.lead_agent_uses_open_times else fallback


@dataclass(frozen=True)
class LeadBooking:
    """What the booking service knows about one lead thread."""

    booking_links: dict[str, str]
    own_showings: list[OwnShowing]


def lead_link(unit: str, token: str) -> str:
    """A unit's booking page, with a lead thread's token."""
    base = bookings.public_base_url()
    return f"{base}/showings/{quote(unit, safe='')}?{urlencode({'t': token})}"


def _page_answers(settings: ShowingBookingSettings, unit: str, has_place: bool) -> bool:
    """Whether a unit's booking page answers a lead: public booking is on, and the
    unit may be booked or the lead already has a place there, which it then shows."""
    return public_booking_on(settings, current_environment()) and (
        has_place or unit_open(settings, unit)
    )


def _links(
    settings: ShowingBookingSettings, listing_data: ListingData, token: str, booked: set[str]
) -> dict[str, str]:
    """Each unit's link for one lead; only for units whose booking page answers."""
    links: dict[str, str] = {}
    for listing in listing_data.listings:
        if _page_answers(settings, listing.unit, listing.unit.casefold() in booked):
            links[listing.unit] = lead_link(listing.unit, token)
    return links


async def lead_booking_for(
    source: TourSource, thread_id: str, listing_data: ListingData, now: datetime
) -> LeadBooking | None:
    """The thread's links and own showings, only while the booking source is in use.

    None with any other source, so the case keeps its listings' own links and
    has no own-showings section. None too, logged, when the token or the
    showings cannot be read: the case then reads as it would without them.
    """
    if source is not BOOKING_TOUR_SOURCE:
        return None
    try:
        token = await lead_links.token_for_thread(thread_id, now=now)
        async with AsyncSessionFactory() as session:
            settings = await read_settings(session)
            own_showings = await _own_showings(session, thread_id, now)
    except Exception:
        logfire.exception("zillow lead: lead's booking links and showings unreadable")
        return None
    booked = {own.unit.casefold() for own in own_showings if own.status == "booked"}
    return LeadBooking(
        booking_links=_links(settings, listing_data, token, booked),
        own_showings=own_showings,
    )


async def own_showings_now(
    thread_id: str, now: datetime, *, apart_from_conversation: str | None = None
) -> list[OwnShowing] | None:
    """The thread's own upcoming showings, as a case lists them. Read only.

    Unlike ``lead_booking_for`` it makes no booking link, so a check that only
    reads (an approval comparing the showings with its draft's) leaves no trace.
    ``apart_from_conversation`` leaves out places booked for that conversation's
    own reply, which its draft could not list. None, logged, when they cannot be
    read.
    """
    try:
        async with AsyncSessionFactory() as session:
            return await _own_showings(session, thread_id, now, apart_from_conversation)
    except Exception:
        logfire.exception("zillow lead: lead's showings unreadable")
        return None


async def _own_showings(
    session: AsyncSession,
    thread_id: str,
    now: datetime,
    apart_from_conversation: str | None = None,
) -> list[OwnShowing]:
    query = (
        select(ShowingAttendee, Showing)
        .join(Showing, Showing.id == ShowingAttendee.showing_id)
        .where(
            ShowingAttendee.zillow_thread_id == thread_id,
            Showing.starts_at > now,
            # A place booked for a reply that was never sent: the
            # lead never heard of it (``lead_bookings.py``).
            ShowingAttendee.cancel_reason.is_distinct_from("reply_not_sent"),
        )
        .order_by(Showing.starts_at, ShowingAttendee.id)
    )
    if apart_from_conversation is not None:
        query = query.where(
            ShowingAttendee.lead_conversation_id.is_distinct_from(apart_from_conversation)
        )
    rows = (await session.execute(query)).all()
    return [
        _own(attendee, showing).model_copy(update={"unit": key})
        for attendee, showing in rows
        for key in (attendee.requested_units or [showing.unit])
    ]


def _own(attendee: ShowingAttendee, showing: Showing) -> OwnShowing:
    if attendee.status == "booked" and showing.status == "scheduled":
        provisional = attendee.source == "lead_agent" and attendee.texts_consent_at is None
        return OwnShowing(
            unit=(attendee.requested_units or [showing.unit])[0],
            start=showing.starts_at,
            status="booked",
            details_added=not provisional,
        )
    return OwnShowing(
        unit=(attendee.requested_units or [showing.unit])[0],
        start=showing.starts_at,
        status="cancelled",
        cancelled_by=attendee.cancel_reason or showing.cancel_reason,
    )
