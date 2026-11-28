"""When the showing notices job next has something to do: its wake-up's time.

The job (``holds.scheduled_run``) used to run every minute. It is now the
queue's wake-up job (``apscheduler_service/wakeups.py``), set for ``next_due``:
the earliest of the moments below. Each is read from ``showing_notices`` and
``showings``; nothing about the schedule is kept anywhere else.

Rows with a time of their own:

- a pending notice, at its ``not_before`` (a host's or residents' text held to
  8 AM, a retry, a delivery check's later time);
- a pending notice whose send started, when it counts as cut off
  (``outbox.INTERRUPTED_AFTER``);
- a held notice, when its confirmation's report is no longer waited for
  (``holds.REPORT_WAIT``);
- the team's alerts: a notice that failed or may have gone, when it did; a
  pending or held one, when it counts as stuck (``alerts.py``); and, until the
  team is alerted, any notice that needs it, a minute after the last run;
- a committed change to the showings, their people or their notices
  (``holds._wake_on_notice_changes``): a person marked as having come after all
  is owed the apply text at once.

Notices made only once they are due, from the showings:

- 8 AM on each day with a scheduled showing (``reminders.py``: the prospects',
  leads' and residents' reminders; ``daily_texts.py``: the host's morning text);
- 1 hour before each scheduled showing (the prospect's 1-hour text);
- 2 hours after each showing that went ahead (the apply text);
- a unit whose residents were looked up with no one to text, when it is looked
  up again (``reminders.LOOK_AGAIN_AFTER``).

``last`` is when the last complete run started (a run with a step that failed
does not count, so its moments stay due); None until one has, after startup,
when the job is due at once. A run takes everything due by its own
``now``, so a moment at or before ``last`` is done and only later ones count:
a moment that passed and is still owed nothing (a reminder for someone who
booked after 8 AM, say) does not wake the job again. Work that was due by the
last run and is still waiting, a held invite whose confirmation has no report
yet or a text waiting for a lead's reply to settle, is looked at again a minute
after that run (``RECHECK``), as the job did every minute.

While a showing is within the days these steps look at, the job also runs at
least every 30 minutes from 8 AM to 9 PM (``SWEEP``): a safety net for anything
due that this list missed, in the hours texts go. With no showing near and
nothing waiting, it is idle.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import aliased

from api.src.database.database import AsyncSessionFactory
from api.src.rental_listings import service as listings_service
from api.src.showing_bookings import alerts, delivery_checks, holds, outbox, reminders, residents
from api.src.showing_bookings.models import Showing, ShowingNotice

# Work due by the last run and still waiting is looked at again this soon.
RECHECK = timedelta(minutes=1)
# While a showing is near, the job runs at least this often in the daytime.
SWEEP = timedelta(minutes=30)


def _morning(starts_at: datetime, timezone: str) -> datetime:
    """8 AM on the showing's day, in the rules' time zone."""
    zone = ZoneInfo(timezone)
    day = starts_at.astimezone(zone).date()
    return datetime.combine(day, reminders.DAY_OF, zone)


def _today(moment: datetime, timezone: str) -> date:
    return moment.astimezone(ZoneInfo(timezone)).date()


def _sweep(last: datetime, timezone: str) -> datetime:
    """``SWEEP`` after ``last``, moved to 8 AM when that falls outside 8 AM to 9 PM."""
    moment = last + SWEEP
    return residents.next_daytime(moment, timezone) or moment


async def next_due(last: datetime | None, *, changed_at: datetime | None = None) -> datetime | None:
    """The earliest moment after ``last`` when the job has something to do, or a
    minute after ``last`` while work due by then is still waiting; None when
    nothing waits and no showing is near.

    ``last`` is None until a run in this process has completed: then it is due
    at once. ``changed_at`` is when a committed change last touched the showings,
    their people or their notices (``holds``), a moment of its own."""
    if last is None:
        return datetime.now(UTC)
    times: list[datetime] = []
    waiting = False
    near = False

    def at(moment: datetime | None) -> None:
        if moment is not None and moment > last:
            times.append(moment)

    async with AsyncSessionFactory() as session:
        timezone = (await listings_service.read_showing_rules(session)).timezone

        pending = await session.execute(
            select(ShowingNotice.not_before, ShowingNotice.sending_started_at).where(
                ShowingNotice.status == "pending"
            )
        )
        for not_before, started in pending:
            if started is not None:
                at(started + outbox.INTERRUPTED_AFTER)
                continue
            if not_before > last:
                times.append(not_before)
            else:
                waiting = True
            if not_before >= last - alerts.LOOKBACK:
                at(not_before + alerts.STUCK_AFTER)

        holder = aliased(ShowingNotice)
        held = await session.execute(
            select(holder.status, holder.delivered_at, holder.created_at)
            .select_from(ShowingNotice)
            .outerjoin(holder, holder.id == ShowingNotice.waits_for_notice_id)
            .where(ShowingNotice.status == "held")
        )
        for status, delivered_at, created_at in held:
            if status == "pending":
                continue  # waits for its confirmation to go, timed by that row
            # Released, stopped or its report read again by the next run.
            waiting = True
            at((delivered_at or created_at) and (delivered_at or created_at) + holds.REPORT_WAIT)
            at(delivered_at and delivered_at + alerts.HELD_STUCK_AFTER)

        failed = await session.scalars(
            select(ShowingNotice.delivered_at).where(
                ShowingNotice.status.in_(alerts.FAILED_STATUSES),
                ShowingNotice.alerted_at.is_(None),
                ShowingNotice.delivered_at > last,
            )
        )
        times.extend(moment for moment in failed if moment is not None)
        # The team not yet alerted about a notice that needs it, by the alerts' own
        # rule: more than one run's worth, or one saved by a request in between.
        unalerted = await session.scalar(
            select(ShowingNotice.id)
            .outerjoin(holder, holder.id == ShowingNotice.waits_for_notice_id)
            .where(ShowingNotice.alerted_at.is_(None), alerts.needs_team(last, holder))
            .limit(1)
        )
        if unalerted is not None:
            waiting = True

        showings = await session.execute(
            select(Showing.starts_at, Showing.status).where(
                Showing.starts_at > last - delivery_checks.APPLY_LOOKBACK,
                Showing.starts_at <= last + reminders.LOOKAHEAD + timedelta(days=1),
            )
        )
        for starts_at, status in showings:
            if status == "scheduled" and starts_at > last:
                at(_morning(starts_at, timezone))
                at(starts_at - delivery_checks.HOUR_BEFORE)
                near = near or starts_at <= last + reminders.LOOKAHEAD
            if status != "cancelled":
                at(starts_at + delivery_checks.APPLY_AFTER)
                near = near or starts_at + delivery_checks.APPLY_AFTER > last

    at(changed_at)
    today = _today(last, timezone)
    for (_unit, day), looked in reminders.looked_up().items():
        if day >= today:
            at(looked + reminders.LOOK_AGAIN_AFTER)

    if waiting:
        times.append(last + RECHECK)
    if near:
        times.append(_sweep(last, timezone))
    return min(times, default=None)
