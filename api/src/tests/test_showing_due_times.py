"""The showing notices job runs on a wake-up (``due_times.py``), not every minute.

The main test replays a real-looking day both ways, through the public routes
with the stand-ins of ``showing_public.py``: once with the job every minute, as
it ran before, and once woken only at ``due_times.next_due`` (and a minute
after each booking, as a committed change wakes it). The same texts, invites
and emails must go, with the same words, within a minute of each other.
Names and numbers are made up.
"""

import re
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from api.src.apscheduler_service import wakeups
from api.src.database.database import AsyncSessionFactory
from api.src.showing_bookings import due_times, holds, open_times, reminders
from api.src.showing_bookings.models import Showing, ShowingAttendee, ShowingNotice
from api.src.tests.showing_helpers import clear_showing_data, store_settings
from api.src.tests.showing_public import (
    ALEX_MOBILE,
    CASEY_MOBILE,
    ROBIN_MOBILE,
    TUESDAY,
    add_world_rows,
    at,
    booking,
)
from api.src.tests.test_showing_notice_schedule import (  # noqa: F401
    RESIDENT,
    book,
    cancel,
    casey,
    robin,
    run,
    world,
)

STEP = timedelta(minutes=1)
SAME_TIME = timedelta(minutes=1)


def on_tuesday(hour: int, minute: int = 0) -> datetime:
    return at(hour, minute, day=TUESDAY)


# ---------------------------------------------------------------------------
# The day, both ways
# ---------------------------------------------------------------------------


async def fresh(world) -> None:  # noqa: F811
    """Empty the showing tables and set the world up again, for the second way."""
    await clear_showing_data()
    await add_world_rows(world)
    await store_settings(send_mode="test")
    reminders.forget_lookups()
    open_times.forget_free_busy()


async def act(world, when: datetime, step) -> None:  # noqa: F811
    world.now = when
    await step(world)


def booked(body, mobile: str):
    async def step(world) -> None:  # noqa: F811
        await book(world, body)
        world.texts.report(mobile, "delivered")

    return step


def cancelled(mobile: str):
    async def step(world) -> None:  # noqa: F811
        async with AsyncSessionFactory() as session:
            token = await session.scalar(
                select(ShowingAttendee.cancel_token).where(ShowingAttendee.mobile == mobile)
            )
        await cancel(world, token)

    return step


async def sent() -> dict[tuple, list[tuple[datetime, str]]]:
    """What went: by kind, recipient and showing start, each one's time and words,
    in the order they went (a host gets two texts about one showing when two
    people join it)."""
    async with AsyncSessionFactory() as session:
        rows = (
            await session.execute(
                select(ShowingNotice, Showing.starts_at)
                .join(Showing, Showing.id == ShowingNotice.showing_id)
                .where(ShowingNotice.status == "sent")
                .order_by(ShowingNotice.delivered_at, ShowingNotice.id)
            )
        ).all()
    went: dict[tuple, list[tuple[datetime, str]]] = {}
    for notice, starts_at in rows:
        words = notice.payload.get("body") or notice.payload.get("summary") or ""
        # Each booking's cancel link is random; the rest of the words must match.
        words = re.sub(r"/cancel/[A-Za-z0-9_-]+", "/cancel/…", words)
        went.setdefault((notice.kind, notice.recipient, starts_at), []).append(
            (notice.delivered_at, words)
        )
    return went


async def every_minute(world, events, windows) -> dict:  # noqa: F811
    """The job as it ran before: a run each minute, ended early with nothing to do.

    Only the minutes inside ``windows`` are run, to keep the test quick: the
    hours left out are ones where nothing can go (between bookings at night,
    every text waits for 8 AM). Leaving out a minute where something would have
    gone only delays it here, so the comparison would fail, never pass wrongly.
    """
    events = list(events)
    for start, end in windows:
        now = start
        while now <= end:
            while events and events[0][0] <= now:
                await act(world, *events.pop(0))
            if await holds.anything_to_do(now):
                await run(world, now)
            now += STEP
    assert not events, "an event fell outside the windows"
    return await sent()


async def woken(world, events, end: datetime) -> tuple[dict, list[datetime]]:  # noqa: F811
    """The job as it runs now: at ``next_due`` after each run, and a minute after a
    change (``holds.AFTER_CHANGE``), the wake-up placed as ``wakeups.wake`` places it."""
    events = list(events)
    last = events[0][0] - timedelta(hours=1)
    wake_at: datetime | None = None
    runs: list[datetime] = []

    changed_at: datetime | None = None

    async def placed(not_sooner: datetime) -> datetime | None:
        due = await due_times.next_due(last, changed_at=changed_at)
        return None if due is None else max(due, not_sooner)

    while events or wake_at is not None:
        if events and (wake_at is None or events[0][0] <= wake_at):
            when, step = events.pop(0)
            await act(world, when, step)
            changed_at = when
            wake_at = await placed(when + holds.AFTER_CHANGE)
            continue
        if wake_at > end:
            break
        now = wake_at
        await run(world, now)
        runs.append(now)
        last = now
        wake_at = await placed(now + wakeups.RERUN_GAP)
    return await sent(), runs


async def both_ways(world, monkeypatch, events, windows) -> None:  # noqa: F811
    world.residents.add("Morgan Ellis", RESIDENT, unit="320-03")
    before = await every_minute(world, events, windows)
    await fresh(world)
    # Without the safety sweep: the moments alone must send everything.
    monkeypatch.setattr(due_times, "SWEEP", timedelta(days=30))
    after, runs = await woken(world, events, windows[-1][1])

    assert before, "nothing went: the scenario is wrong"
    assert set(after) == set(before)
    for key, went in before.items():
        woke = after[key]
        assert len(woke) == len(went), key
        for (when, words), (woke_when, woke_words) in zip(went, woke, strict=True):
            assert woke_words == words, key
            assert abs(woke_when - when) <= SAME_TIME, (key, when, woke_when)
    # The point: a run when something is due, not one a minute.
    minutes = (windows[-1][1] - events[0][0]) / STEP
    assert len(runs) < minutes / 20, len(runs)


@pytest.mark.asyncio
async def test_a_day_like_the_first_real_one_sends_the_same_woken_when_due(
    world,  # noqa: F811
    monkeypatch,
):
    """Two showings booked the day before, one after hours, and someone joining the
    second that morning: confirmations, invites, the host's and residents' texts,
    8 AM reminders, texts 1 hour before and apply texts."""
    events = [
        (on_tuesday(18), booked(booking(at(11, 30)), ALEX_MOBILE)),
        (on_tuesday(22, 30), booked(robin(at(13, 30)), ROBIN_MOBILE)),
        (at(9), booked(casey(at(13, 30)), CASEY_MOBILE)),
    ]
    windows = [
        (on_tuesday(18), on_tuesday(18, 15)),
        (on_tuesday(22, 30), on_tuesday(22, 45)),
        (at(7, 55), at(15, 35)),
    ]
    await both_ways(world, monkeypatch, events, windows)


@pytest.mark.asyncio
async def test_a_same_day_booking_and_a_cancellation_send_the_same_woken_when_due(
    world,  # noqa: F811
    monkeypatch,
):
    """Booked that morning after 8 AM (no reminder, but the text 1 hour before),
    another booked and then cancelled: the host's and residents' texts on each."""
    events = [
        (at(8, 30), booked(booking(at(11, 30)), ALEX_MOBILE)),
        (at(9), booked(robin(at(16)), ROBIN_MOBILE)),
        (at(10, 15), cancelled(ROBIN_MOBILE)),
    ]
    windows = [(at(8, 30), at(13, 35))]
    await both_ways(world, monkeypatch, events, windows)


async def book_event(world, when: datetime, body, mobile: str) -> None:  # noqa: F811
    await act(world, when, booked(body(), mobile))


# ---------------------------------------------------------------------------
# The moments, one by one
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_with_no_showing_and_nothing_waiting_the_job_is_idle(world):  # noqa: F811
    assert await due_times.next_due(on_tuesday(12)) is None


@pytest.mark.asyncio
async def test_a_booking_after_hours_wakes_the_job_at_8_am_for_the_host_and_residents(
    world,  # noqa: F811
):
    world.residents.add("Morgan Ellis", "+14125550142", unit="320-03")
    await book_event(world, on_tuesday(22, 30), lambda: booking(at(16)), ALEX_MOBILE)
    last = on_tuesday(22, 31)
    await run(world, last)

    # The held invite is released by that run; the host's and residents' texts
    # wait for 8 AM, the same moment as the reminders, and so does the safety
    # sweep, which runs only from 8 AM to 9 PM.
    assert await due_times.next_due(last) == at(8)
    async with AsyncSessionFactory() as session:
        waiting = (
            await session.scalars(
                select(ShowingNotice.not_before).where(ShowingNotice.status == "pending")
            )
        ).all()
    assert waiting and set(waiting) == {at(8)}
    # Overnight, past the sweeps, 8 AM is next.
    assert await due_times.next_due(at(7, 50)) == at(8)


@pytest.mark.asyncio
async def test_the_texts_1_hour_before_and_2_hours_after_are_moments_of_their_own(
    world,  # noqa: F811
):
    await book_event(world, on_tuesday(18), lambda: booking(at(16)), ALEX_MOBILE)
    await run(world, on_tuesday(18, 1))
    assert await due_times.next_due(at(14, 50)) == at(15)  # 1 hour before
    assert await due_times.next_due(at(17, 50)) == at(18)  # 2 hours after


@pytest.mark.asyncio
async def test_a_moment_that_passed_owed_nothing_does_not_wake_the_job_again(
    world,  # noqa: F811
):
    """Booked at 9 AM: no reminder is owed, and 8 AM is behind the last run."""
    await book_event(world, at(9), lambda: booking(at(16)), ALEX_MOBILE)
    await run(world, at(9, 1))
    due = await due_times.next_due(at(9, 1))
    assert due == at(9, 1) + due_times.SWEEP


@pytest.mark.asyncio
async def test_an_invite_waiting_for_its_confirmations_report_is_looked_at_each_minute(
    world,  # noqa: F811
):
    world.now = on_tuesday(18)
    world.texts.report(ALEX_MOBILE, "sent")  # Quo has no final report yet
    await book(world, booking(at(16)))
    last = on_tuesday(18, 1)
    await run(world, last)
    assert await due_times.next_due(last) == last + due_times.RECHECK


@pytest.mark.asyncio
async def test_a_unit_looked_up_with_no_one_to_text_wakes_the_job_when_it_may_be_again(
    world,  # noqa: F811
    monkeypatch,
):
    """The residents' reminder found no one; the unit is looked up again an hour on."""
    looked = at(8)
    monkeypatch.setitem(reminders._looked_up, ("320-03", looked.date()), looked)
    assert await due_times.next_due(at(8, 30)) == looked + reminders.LOOK_AGAIN_AFTER
    # A day already past is not looked up again.
    assert await due_times.next_due(at(9, 30, day=looked.date().replace(day=15))) is None


# ---------------------------------------------------------------------------
# A committed change wakes the job; each run sets the next wake-up
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_committed_booking_wakes_the_job_a_minute_out(world, monkeypatch):  # noqa: F811
    import asyncio

    wake = AsyncMock()
    monkeypatch.setattr(holds.wakeups, "wake", wake)
    holds._wake_on_notice_changes()
    try:
        await book_event(world, on_tuesday(18), lambda: booking(at(16)), ALEX_MOBILE)
        await asyncio.sleep(0)
    finally:
        holds._stop_waking_on_notice_changes()
    wake.assert_awaited_with(holds.JOB_ID, min_delay=holds.AFTER_CHANGE)


@pytest.mark.asyncio
async def test_marking_attendance_wakes_the_job(world, monkeypatch):  # noqa: F811
    """Only the person's row changes, no notice: still a change that wakes it."""
    import asyncio

    from sqlalchemy import update

    await book_event(world, on_tuesday(18), lambda: booking(at(16)), ALEX_MOBILE)
    wake = AsyncMock()
    monkeypatch.setattr(holds.wakeups, "wake", wake)
    monkeypatch.setattr(holds, "_changed_at", None)
    holds._wake_on_notice_changes()
    try:
        async with AsyncSessionFactory() as session, session.begin():
            await session.execute(update(ShowingAttendee).values(attendance="attended"))
        await asyncio.sleep(0)
    finally:
        holds._stop_waking_on_notice_changes()
    wake.assert_awaited_with(holds.JOB_ID, min_delay=holds.AFTER_CHANGE)
    assert holds._changed_at is not None


@pytest.mark.asyncio
async def test_the_jobs_own_writes_do_not_wake_it_again(world, monkeypatch):  # noqa: F811
    """A run that sends something, or reads a text's status back, must not count
    its own write as a change: that would run it again every 5 seconds."""
    import asyncio

    from sqlalchemy import update

    await book_event(world, on_tuesday(18), lambda: booking(at(16)), ALEX_MOBILE)
    wake = AsyncMock()
    monkeypatch.setattr(holds.wakeups, "wake", wake)
    monkeypatch.setattr(holds, "_changed_at", None)

    async def writes(**_kwargs):
        async with AsyncSessionFactory() as session, session.begin():
            await session.execute(update(ShowingNotice).values(provider_status="sent"))
        return holds.SendPendingReport()

    monkeypatch.setattr(holds, "send_pending", writes)
    monkeypatch.setattr(holds, "anything_to_do", AsyncMock(return_value=True))
    holds._wake_on_notice_changes()
    try:
        await holds.scheduled_run()
        await asyncio.sleep(0)
    finally:
        holds._stop_waking_on_notice_changes()
    assert holds._changed_at is None
    # Only the run's own re-arm, nothing from its write.
    assert [call.kwargs["min_delay"] for call in wake.await_args_list] == [wakeups.RERUN_GAP]


@pytest.mark.asyncio
async def test_a_savepoint_released_is_not_the_commit(world, monkeypatch):  # noqa: F811
    import asyncio

    from sqlalchemy import update

    wake = AsyncMock()
    monkeypatch.setattr(holds.wakeups, "wake", wake)
    holds._wake_on_notice_changes()
    try:
        async with AsyncSessionFactory() as session, session.begin():
            await session.execute(update(ShowingAttendee).values(attendance="attended"))
            async with session.begin_nested():
                pass  # released here: nothing is committed yet
            await asyncio.sleep(0)
            wake.assert_not_awaited()
        await asyncio.sleep(0)
    finally:
        holds._stop_waking_on_notice_changes()
    wake.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_rolled_back_change_wakes_nothing(world, monkeypatch):  # noqa: F811
    import asyncio

    wake = AsyncMock()
    monkeypatch.setattr(holds.wakeups, "wake", wake)
    holds._wake_on_notice_changes()
    try:
        with pytest.raises(RuntimeError):
            async with AsyncSessionFactory() as session, session.begin():
                await session.execute(
                    ShowingNotice.__table__.update().values(attempts=ShowingNotice.attempts)
                )
                raise RuntimeError("rolled back")
        await asyncio.sleep(0)
    finally:
        holds._stop_waking_on_notice_changes()
    wake.assert_not_awaited()


@pytest.mark.asyncio
async def test_each_run_records_its_time_and_sets_the_next_wake_up(monkeypatch):
    wake = AsyncMock()
    monkeypatch.setattr(holds.wakeups, "wake", wake)
    monkeypatch.setattr(holds, "anything_to_do", AsyncMock(return_value=False))
    monkeypatch.setattr(holds, "_last_run_at", None)
    await holds.scheduled_run()
    assert holds._last_run_at is not None
    wake.assert_awaited_once()
    assert wake.await_args.args == (holds.JOB_ID,)
    assert wake.await_args.kwargs["min_delay"] == wakeups.RERUN_GAP


@pytest.mark.asyncio
async def test_a_run_with_a_failed_step_keeps_its_moments_and_tries_again_in_a_minute(
    monkeypatch,
):
    """The 1-hour text's 15 minutes must not be used up by a database blip."""
    from api.src.showing_bookings.holds import SendPendingReport

    wake = AsyncMock()
    monkeypatch.setattr(holds.wakeups, "wake", wake)
    monkeypatch.setattr(holds, "anything_to_do", AsyncMock(return_value=True))
    monkeypatch.setattr(
        holds,
        "send_pending",
        AsyncMock(return_value=SendPendingReport(failed_steps=["daily_texts"])),
    )
    before = at(18, 29)
    monkeypatch.setattr(holds, "_last_run_at", before)
    await holds.scheduled_run()
    assert holds._last_run_at == before
    assert wake.await_args.kwargs["min_delay"] == holds.AFTER_FAILED_STEP


@pytest.mark.asyncio
async def test_after_startup_the_job_is_due_at_once():
    """Whatever came due while the API was down: no run has completed here yet."""
    before = datetime.now(UTC)
    assert await due_times.next_due(None) >= before


@pytest.mark.asyncio
async def test_a_change_is_a_moment_of_its_own(world):  # noqa: F811
    """Marked as having come after all, 3 hours after the start: the apply text is
    owed now, though its moment has passed."""
    await book_event(world, on_tuesday(18), lambda: booking(at(16)), ALEX_MOBILE)
    await run(world, at(19))
    changed = at(19, 10)
    assert await due_times.next_due(at(19), changed_at=changed) == changed
    assert await due_times.next_due(at(19, 11), changed_at=changed) != changed


@pytest.mark.asyncio
async def test_a_notice_the_team_was_not_alerted_about_is_looked_at_again(world):  # noqa: F811
    from sqlalchemy import update

    await book_event(world, on_tuesday(18), lambda: booking(at(16)), ALEX_MOBILE)
    await run(world, on_tuesday(18, 1))
    async with AsyncSessionFactory() as session, session.begin():
        await session.execute(
            update(ShowingNotice)
            .where(ShowingNotice.kind == "prospect_reminder")
            .values(status="failed")
        )
        await session.execute(
            update(ShowingNotice)
            .where(ShowingNotice.id == select(func.min(ShowingNotice.id)).scalar_subquery())
            .values(status="failed", delivered_at=on_tuesday(18, 1), alerted_at=None)
        )
    last = on_tuesday(18, 5)
    assert await due_times.next_due(last) == last + due_times.RECHECK
