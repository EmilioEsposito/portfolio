"""The apartments on one calendar visit. Mutations hold the booking lock."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import String, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.rental_listings import service
from api.src.rental_listings.schema import RentalListing, ShowingRules
from api.src.showing_bookings import open_times, resident_notices, residents, settings
from api.src.showing_bookings.models import Showing, ShowingAttendee, ShowingNotice


def policy(listing: RentalListing, start: datetime, rules: ShowingRules) -> str:
    return listing.resident_policy.for_day(start.astimezone(ZoneInfo(rules.timezone)).date())


async def additions(
    session: AsyncSession,
    showing: Showing,
    listing: RentalListing,
    requested: list[str],
    rules: ShowingRules,
    now: datetime,
    *,
    new: bool,
    manual: bool = False,
) -> list[RentalListing]:
    """Check direct links only. An unavailable extra can never silently break a promise."""
    from api.src.showing_bookings.bookings import Refused

    if not manual and any(key not in listing.show_with for key in requested):
        raise Refused(
            409,
            "invalid_pair",
            "Those apartments are not offered together. Refresh the available times.",
        )
    units = list(dict.fromkeys(requested))
    if new:
        units.extend(
            key
            for key, link in listing.show_with.items()
            if link.mode == "auto" and key not in units
        )
    if not units:
        return []
    config = await settings.read_settings(session)
    overlapping = await session.scalars(
        select(Showing).where(
            Showing.status == "scheduled",
            Showing.id != showing.id,
            Showing.starts_at < showing.ends_at,
            Showing.ends_at > showing.starts_at,
        )
    )
    busy = {key for other in overlapping for key in other.itinerary}
    result = []
    for key in units:
        other = await service.read_listing(session, key)
        if (
            not other
            or other.unit != key
            or not settings.unit_open(config, key)
            or not open_times.on_offer(other, now.astimezone(ZoneInfo(rules.timezone)).date())
        ):
            reason = "is not available for booking."
        elif key in showing.itinerary:
            if (await statuses(session, [showing]))[showing.id][key] == "attention":
                raise Refused(
                    409,
                    "unit_unavailable",
                    f"Unable to confirm {key}. Check notice before adding it.",
                )
            if manual:
                raise Refused(409, "already_included", f"{key} is already on this showing.")
            continue
        elif key in busy:
            reason = "already has a separate showing at this time."
        elif await session.scalar(
            select(ShowingNotice.id).where(
                ShowingNotice.showing_id == showing.id,
                ShowingNotice.resident_unit == key,
                ShowingNotice.kind == residents.CANCELLED_KIND,
            )
        ):
            reason = "has already been cancelled for this visit."
        else:
            problem = open_times.start_problem(showing.starts_at, other, rules, now)
            # A team member can add a verified empty apartment to an existing visit.
            if problem and not (
                manual
                and problem[0] == "inside_notice"
                and policy(other, showing.starts_at, rules) == "vacant"
            ):
                reason = problem[1]
            else:
                result.append(other)
                continue
        if key in requested:
            raise Refused(409, "unit_unavailable", f"Cannot include {key}. {reason}")
    return result


def include(
    showing: Showing, listing: RentalListing, rules: ShowingRules, *, owner: int | None = None
) -> None:
    showing.stops = {
        **showing.itinerary,
        listing.unit: {
            "address": listing.address,
            "policy": policy(listing, showing.starts_at, rules),
            "owner": owner,
        },
    }


async def announce(
    session: AsyncSession,
    showing: Showing,
    listing: RentalListing,
    rules: ShowingRules,
    now: datetime,
    *,
    owner: int | None = None,
    held_by: int | None = None,
    found: residents.Found | None = None,
) -> int | None:
    if policy(listing, showing.starts_at, rules) != "normal":
        return None
    found = found or await resident_notices.find_for(listing.unit, showing.starts_at, rules)
    notice = await resident_notices.queue_new_showing(
        session,
        showing,
        found,
        rules=rules,
        now=now,
        waits_for_notice_id=held_by,
        unit=listing.unit,
        owner=owner,
    )
    if not found.mobiles and not found.problem:
        showing.stops = {
            **showing.itinerary,
            listing.unit: {**showing.itinerary[listing.unit], "policy": "no_lease"},
        }
    return notice.id if notice else None


def requests(person: ShowingAttendee, showing: Showing) -> list[str]:
    return person.requested_units or [showing.unit]


async def refresh_host(session: AsyncSession, showing: Showing, now: datetime, change: str) -> None:
    from api.src.showing_bookings import host_event, outbox
    from api.src.showing_bookings.models import ShowingAgentRecord

    host = await session.get_one(ShowingAgentRecord, showing.agent_id)
    payload = await host_event.render(
        session, showing, calendar_id=await host_event.showings_calendar(session, host)
    )
    if payload:
        await outbox.enqueue(
            session,
            kind=host_event.UPDATE_KIND,
            channel="calendar_event",
            showing_id=showing.id,
            recipient=host.email,
            recipient_key=f"agent:{host.id}:{change}",
            payload=payload,
            now=now,
        )


async def change_unit(
    showing_id: int,
    unit: str,
    *,
    now: datetime,
    action: str = "add",
    attendee_id: int | None = None,
    expected: str | None = None,
    preview: bool = False,
) -> str:
    """One shared path for staff and approval-gated Sernia AI actions."""
    from api.src.database.database import AsyncSessionFactory
    from api.src.showing_bookings import bookings, cancelling

    async with AsyncSessionFactory() as session, session.begin():
        await cancelling.lock_bookings(session)
        showing = await session.get(Showing, showing_id)
        if not showing or showing.status != "scheduled" or showing.starts_at <= now:
            raise bookings.Refused(409, "gone", "This visit has already started or was cancelled.")
        rules = await service.read_showing_rules(session)
        stop = showing.itinerary.get(unit)
        if action == "request":
            if (await statuses(session, [showing]))[showing.id].get(unit) == "attention":
                raise bookings.Refused(
                    409, "check_required", "Verify resident notice before promising this unit."
                )
            party = await session.get(ShowingAttendee, attendee_id) if attendee_id else None
            if not stop or not party or party.showing_id != showing.id or party.status != "booked":
                raise bookings.Refused(
                    409, "gone", "This booking or unit is no longer on this visit."
                )
            if unit not in requests(party, showing):
                party.requested_units = [*requests(party, showing), unit]
                await session.flush()
                await refresh_host(session, showing, now, f"requested:{party.id}:{unit}")
            return f"Recorded {unit} for {party.name}."
        if action == "resolve":
            if not stop:
                raise bookings.Refused(409, "gone", "Unit is no longer included.")
            showing.stops = {
                **showing.itinerary,
                unit: {**stop, "resolved_at": now.isoformat(), "attention": None},
            }
            if showing.unit == unit:
                showing.resident_attention = None
            return f"Recorded the team’s notice check for {unit}."
        if action == "remove":
            people = await session.scalars(
                select(ShowingAttendee).where(
                    ShowingAttendee.showing_id == showing.id, ShowingAttendee.status == "booked"
                )
            )
            if (
                not stop
                or len(showing.itinerary) == 1
                or any(unit in requests(person, showing) for person in people)
            ):
                raise bookings.Refused(
                    409,
                    "requested",
                    "Someone has booked this apartment. Review their booking before removing it.",
                )
            await remove_stop(session, showing, unit, now)
            return "Removed the optional apartment."
        listing = await service.read_listing(session, unit)
        if not listing:
            raise bookings.Refused(404, "unknown", "Choose an active listing.")
        await additions(session, showing, listing, [unit], rules, now, new=False, manual=True)
        notice = policy(listing, showing.starts_at, rules)
        consequence = (
            "This queues its resident notice."
            if notice == "normal"
            else f"Resident notices are off ({notice})."
        )
        local = showing.starts_at.astimezone(ZoneInfo(rules.timezone))
        effect = f"Add {unit} to showing {showing.id} on {local:%b %d at %I:%M %p} meeting at {showing.meeting}. {consequence}"
        if preview:
            return effect
        if expected is not None and expected != effect:
            raise bookings.Refused(
                409, "changed", "The visit or notification settings changed. Review it again."
            )
        include(showing, listing, rules)
        await announce(session, showing, listing, rules, now)
        await refresh_host(session, showing, now, f"add:{unit}:{now.isoformat()}")
        return effect


async def undo_extras(session: AsyncSession, showing: Showing, owner: int, now: datetime) -> None:
    """A failed join must not notify a home requested only by that party."""
    added = {unit for unit, stop in showing.itinerary.items() if stop.get("owner") == owner}
    if not added:
        return
    parties = await session.scalars(
        select(ShowingAttendee).where(
            ShowingAttendee.showing_id == showing.id, ShowingAttendee.status == "booked"
        )
    )
    for person in parties:
        added.difference_update(requests(person, showing))
    for unit in added:
        await remove_stop(session, showing, unit, now)


async def remove_stop(session: AsyncSession, showing: Showing, unit: str, now: datetime) -> None:
    from api.src.showing_bookings import cancelling

    await cancelling._stop(
        session, (ShowingNotice.showing_id == showing.id) & (ShowingNotice.resident_unit == unit)
    )
    await resident_notices.queue_cancellation(session, showing, unit=unit, now=now)
    showing.stops = {key: stop for key, stop in showing.itinerary.items() if key != unit}
    if unit == showing.unit:
        showing.resident_attention = None
    # A never-sent stop can be added back. Keep the cancelled row for the
    # audit trail without letting it claim the next announcement's unique key.
    await session.execute(
        update(ShowingNotice)
        .where(
            ShowingNotice.showing_id == showing.id,
            ShowingNotice.kind == residents.NEW_SHOWING_KIND,
            ShowingNotice.resident_unit == unit,
            ShowingNotice.status == "cancelled",
            ShowingNotice.last_error.in_(
                [cancelling.STOPPED_NOTE, *resident_notices._stopped_with_its_confirmation()]
            ),
        )
        .values(recipient_key="removed:" + ShowingNotice.id.cast(String)),
        execution_options={"synchronize_session": False},
    )
    await refresh_host(session, showing, now, f"drop:{unit}:{now.isoformat()}")


async def statuses(session: AsyncSession, showings: list[Showing]) -> dict[int, dict[str, str]]:
    result = {}
    for showing in showings:
        result[showing.id] = {
            key: ("attention" if stop.get("attention") else stop.get("policy", "normal"))
            for key, stop in showing.itinerary.items()
        }
    if not result:
        return result
    visits = {visit.id: visit for visit in showings}
    for row in await session.scalars(
        select(ShowingNotice).where(
            ShowingNotice.showing_id.in_(result),
            ShowingNotice.kind == residents.NEW_SHOWING_KIND,
            ~ShowingNotice.recipient_key.startswith("removed:"),
        )
    ):
        showing = visits[row.showing_id]
        unit = row.resident_unit or showing.unit
        if unit not in result[showing.id] or result[showing.id][unit] == "attention":
            continue
        # Resident announcements due together can be folded into one SMS.
        # The absorbed row itself says cancelled, even after successful delivery.
        if row.status == "cancelled":
            combined = await session.scalar(
                select(ShowingNotice).where(
                    ShowingNotice.payload["merged_ids"].contains([row.id]),
                    ShowingNotice.resident_unit == unit,
                )
            )
            if combined:
                row = combined
        state = row.status
        if (
            row.alerted_at
            or state in ("failed", "unknown", "cancelled")
            or row.provider_status in ("failed", "undelivered")
        ):
            state = "attention"
        result[showing.id][unit] = state
    for showing in showings:
        for key, stop in showing.itinerary.items():
            if stop.get("resolved_at"):
                result[showing.id][key] = "resolved"
    return result
