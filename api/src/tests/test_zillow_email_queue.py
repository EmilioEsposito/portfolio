"""The durable Zillow email queue, exercised against a real database.

Each test names the failure it guards against: a lost lead, a duplicated
reply, two workers on one thread, or a job that retries forever.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from api.src.database.database import AsyncSessionFactory
from api.src.zillow_leads import queue as queue
from api.src.zillow_leads.handle import Handled
from api.src.zillow_leads.models import ZillowEmailJob
from api.src.zillow_leads.thread import SharedCopy

LEAD = "abc123@convo.zillow.com"
OK = Handled(persisted=True, action="reply", pending=True)
SHARED = SharedCopy("shared-msg", "shared-thread", "<rfc@zillow>")


@pytest_asyncio.fixture(autouse=True)
async def clean_queue(monkeypatch):
    """Empty table, kill switch on, zero debounce, no real agent or Gmail."""

    async def wipe():
        async with AsyncSessionFactory() as s:
            await s.execute(delete(ZillowEmailJob))
            await s.commit()

    await wipe()
    monkeypatch.setattr(queue, "is_sernia_ai_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(
        queue,
        "get_zillow_email_config",
        AsyncMock(return_value={"debounce_seconds": 0, "require_approval": True}),
    )
    monkeypatch.setattr(queue, "_already_completed", AsyncMock(return_value=False))
    monkeypatch.setattr(queue, "handle_thread", AsyncMock(return_value=OK))
    # No Gmail in tests: every email has this copy in the shared mailbox.
    monkeypatch.setattr(queue, "find_shared_copy", AsyncMock(return_value=SHARED))
    yield
    await wipe()


async def enqueue(message_id: str | None = None, thread_id: str = "T1", **kwargs) -> str:
    message_id = message_id or uuid.uuid4().hex
    await queue.enqueue_zillow_email(
        message_id=message_id,
        thread_id=thread_id,
        subject=kwargs.pop("subject", "New lead"),
        from_address=LEAD,
        **kwargs,
    )
    return message_id


async def rows() -> dict[str, ZillowEmailJob]:
    async with AsyncSessionFactory() as s:
        return {r.message_id: r for r in (await s.scalars(select(ZillowEmailJob))).all()}


def later(**delta) -> datetime:
    return datetime.now(UTC) + timedelta(**delta)


class TestEnqueue:
    @pytest.mark.asyncio
    async def test_market_update_newsletter_does_not_queue_or_wake_worker(self, monkeypatch):
        wake = AsyncMock()
        monkeypatch.setattr(queue.wakeups, "wake", wake)
        subject = "Housing market updates: Pittsburgh, 15224"

        assert not await queue.enqueue_zillow_email(
            message_id="newsletter",
            thread_id="newsletter-thread",
            subject=subject,
            from_address='"Zillow" <Market-Updates@mail.zillow.com>',
        )
        assert await rows() == {}
        wake.assert_not_awaited()

        assert await queue.enqueue_zillow_email(
            message_id="lead", thread_id="lead-thread", subject=subject, from_address=LEAD
        )
        assert list(await rows()) == ["lead"]
        wake.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_home_report_does_not_queue_or_wake_worker(self, monkeypatch):
        wake = AsyncMock()
        monkeypatch.setattr(queue.wakeups, "wake", wake)

        assert not await queue.enqueue_zillow_email(
            message_id="home-report",
            thread_id="home-report-thread",
            subject="Your Home Report for 1 Main St - Zestimate and Neighborhood Updates",
            from_address="Zillow <my-home@mail.zillow.com>",
        )
        assert await rows() == {}
        wake.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_redelivery_of_the_same_email_queues_it_once(self):
        """Pub/Sub is at-least-once and label changes re-notify the same email."""
        assert await queue.enqueue_zillow_email(
            message_id="m1", thread_id="T1", subject="s", from_address=LEAD
        )
        for _ in range(3):
            assert not await queue.enqueue_zillow_email(
                message_id="m1", thread_id="T1", subject="s", from_address=LEAD
            )
        assert list(await rows()) == ["m1"]

    @pytest.mark.asyncio
    async def test_a_finished_email_is_never_queued_again(self):
        """A label change days later must not reopen a handled lead."""
        await enqueue("m1")
        await queue.process_zillow_email_queue()
        assert not await queue.enqueue_zillow_email(
            message_id="m1", thread_id="T1", subject="s", from_address=LEAD
        )
        assert (await rows())["m1"].state == "done"

    @pytest.mark.asyncio
    async def test_old_email_is_not_queued(self):
        """A label change on last season's email arrives as a fresh notification."""
        queued = await queue.enqueue_zillow_email(
            message_id="old",
            thread_id="T1",
            subject="s",
            from_address=LEAD,
            received_at=later(days=-30),
        )
        assert not queued
        assert await rows() == {}

    @pytest.mark.asyncio
    async def test_email_date_without_a_timezone_is_read_as_utc(self):
        """Must not raise: a raise makes Pub/Sub redeliver, forever."""
        naive_now = datetime.now(UTC).replace(tzinfo=None)
        assert await queue.enqueue_zillow_email(
            message_id="naive",
            thread_id="T1",
            subject="s",
            from_address=LEAD,
            received_at=naive_now,
        )
        assert not await queue.enqueue_zillow_email(
            message_id="naive-old",
            thread_id="T1",
            subject="s",
            from_address=LEAD,
            received_at=naive_now - timedelta(days=30),
        )
        assert list(await rows()) == ["naive"]

    @pytest.mark.asyncio
    async def test_nothing_is_queued_while_automation_is_off(self, monkeypatch):
        monkeypatch.setattr(queue, "is_sernia_ai_enabled", AsyncMock(return_value=False))
        await enqueue("m1")
        assert await rows() == {}

    @pytest.mark.asyncio
    async def test_debounce_delays_the_first_attempt(self, monkeypatch):
        monkeypatch.setattr(
            queue,
            "get_zillow_email_config",
            AsyncMock(return_value={"debounce_seconds": 300, "require_approval": True}),
        )
        await enqueue("m1")
        assert await queue.claim_next_thread() is None
        assert await queue.claim_next_thread(now=later(seconds=301)) is not None


class TestClaim:
    @pytest.mark.asyncio
    async def test_emails_in_one_thread_are_claimed_together_oldest_first(self):
        first, second = await enqueue(thread_id="T1"), await enqueue(thread_id="T1")
        claim = await queue.claim_next_thread()
        assert [e.message_id for e in claim.emails] == [first, second]
        assert claim.attempt == 1

    @pytest.mark.asyncio
    async def test_first_email_starts_the_window_and_later_ones_ride_along(self, monkeypatch):
        config = AsyncMock(return_value={"debounce_seconds": 300, "require_approval": True})
        monkeypatch.setattr(queue, "get_zillow_email_config", config)
        first = await enqueue(thread_id="T1")
        # Backdate the first email so its window has closed; the second is new.
        async with AsyncSessionFactory() as s:
            row = await s.scalar(select(ZillowEmailJob).where(ZillowEmailJob.message_id == first))
            row.next_attempt_at = later(seconds=-1)
            await s.commit()
        second = await enqueue(thread_id="T1")

        claim = await queue.claim_next_thread()
        assert {e.message_id for e in claim.emails} == {first, second}

    @pytest.mark.asyncio
    async def test_each_thread_gets_its_own_run(self):
        await enqueue(thread_id="T1")
        await enqueue(thread_id="T2")
        a, b = await queue.claim_next_thread(), await queue.claim_next_thread()
        assert {a.thread_id, b.thread_id} == {"T1", "T2"}
        assert await queue.claim_next_thread() is None

    @pytest.mark.asyncio
    async def test_claimed_jobs_are_not_handed_out_twice(self):
        """Two workers must never run the agent on the same thread."""
        await enqueue(thread_id="T1")
        assert await queue.claim_next_thread() is not None
        assert await queue.claim_next_thread() is None

    @pytest.mark.asyncio
    async def test_new_email_waits_while_its_thread_is_being_worked_on(self):
        """A second worker (e.g. the old process during a deploy) must not
        start a run on a lead another run is still handling — with approval
        off, the two could send conflicting replies."""
        await enqueue(thread_id="T1")
        running = await queue.claim_next_thread()
        late = await enqueue(thread_id="T1")
        other = await enqueue(thread_id="T2")

        next_claim = await queue.claim_next_thread()
        assert [e.message_id for e in next_claim.emails] == [other]  # other leads still flow
        assert await queue.claim_next_thread() is None  # T1's new email is held back

        await queue.complete_thread(running)
        follow_up = await queue.claim_next_thread()
        assert [e.message_id for e in follow_up.emails] == [late]

    @pytest.mark.asyncio
    async def test_a_dead_workers_jobs_come_back_when_the_lease_runs_out(self):
        message_id = await enqueue(thread_id="T1")
        crashed = await queue.claim_next_thread()

        assert await queue.claim_next_thread(now=later(minutes=29)) is None
        reclaimed = await queue.claim_next_thread(now=later(minutes=31))
        assert [e.message_id for e in reclaimed.emails] == [message_id]
        assert reclaimed.attempt == 2
        assert reclaimed.lease_token != crashed.lease_token

    @pytest.mark.asyncio
    async def test_reclaimed_batch_keeps_its_conversation_when_a_new_email_arrived(self):
        """The crash window: the run was saved, the worker died before
        marking it done, and another email landed meanwhile. The retry must
        look up the SAME conversation (to see it is already complete) — so
        the new email cannot join the batch and change its identity."""
        original = await enqueue(thread_id="T1")
        crashed = await queue.claim_next_thread()
        late = await enqueue(thread_id="T1")

        reclaimed = await queue.claim_next_thread(now=later(minutes=31))
        assert [e.message_id for e in reclaimed.emails] == [original]
        assert reclaimed.conversation_id == crashed.conversation_id
        assert reclaimed.attempt == 2

        await queue.complete_thread(reclaimed)
        next_batch = await queue.claim_next_thread(now=later(minutes=31))
        assert [e.message_id for e in next_batch.emails] == [late]
        assert next_batch.conversation_id != crashed.conversation_id
        assert next_batch.attempt == 1

    @pytest.mark.asyncio
    async def test_conversation_id_is_recorded_when_the_batch_is_first_claimed(self):
        message_id = await enqueue(thread_id="T1")
        claim = await queue.claim_next_thread()
        row = (await rows())[message_id]
        assert row.conversation_id == claim.conversation_id == f"zillow-T1-{row.id}"

    @pytest.mark.asyncio
    async def test_a_worker_that_lost_its_lease_cannot_overwrite_the_new_owner(self):
        message_id = await enqueue(thread_id="T1")
        stale = await queue.claim_next_thread()
        current = await queue.claim_next_thread(now=later(minutes=31))

        await queue.fail_thread(stale, "slow worker finally gave up")
        assert (await rows())[message_id].state == "running"
        assert (await rows())[message_id].lease_token == current.lease_token

        await queue.complete_thread(current)
        assert (await rows())[message_id].state == "done"

    @pytest.mark.asyncio
    async def test_unprocessed_jobs_expire_instead_of_replying_late(self):
        message_id = await enqueue(thread_id="T1")
        assert await queue.claim_next_thread(now=later(hours=25)) is None
        assert (await rows())[message_id].state == "expired"

    @pytest.mark.asyncio
    async def test_a_job_that_keeps_killing_its_worker_is_parked(self):
        """Three lease expiries in a row: stop handing it out."""
        message_id = await enqueue(thread_id="T1")
        for attempt in range(queue.MAX_ATTEMPTS):
            assert await queue.claim_next_thread(now=later(minutes=31 * attempt)) is not None
        assert await queue.claim_next_thread(now=later(minutes=31 * queue.MAX_ATTEMPTS)) is None
        assert (await rows())[message_id].state == "failed"


class TestProcess:
    @pytest.mark.asyncio
    async def test_successful_run_marks_the_jobs_done(self):
        message_id = await enqueue(thread_id="T1")
        await queue.process_zillow_email_queue()

        row = (await rows())[message_id]
        assert row.state == "done"
        assert row.lease_token is None
        assert row.conversation_id == f"zillow-T1-{row.id}"

    @pytest.mark.asyncio
    async def test_the_lead_agent_gets_the_shared_mailbox_thread(self):
        # The queue holds IDs from the watched mailbox; they do not exist in
        # the shared mailbox the lead agent reads and replies from.
        first = await enqueue(thread_id="T1", subject="Is it available?")
        second = await enqueue(thread_id="T1", subject="Also, pets?")
        await queue.process_zillow_email_queue()

        assert [call.args[0] for call in queue.find_shared_copy.await_args_list] == [first, second]
        call = queue.handle_thread.await_args
        assert call.args == ("shared-thread",)
        assert call.kwargs["conversation_id"].startswith("zillow-T1-")
        metadata = call.kwargs["metadata"]
        assert metadata["trigger_source"] == "zillow_email_event"
        assert metadata["subjects"] == ["Is it available?", "Also, pets?"]
        assert metadata["email_count"] == 2

    @pytest.mark.asyncio
    async def test_zillow_email_never_starts_the_general_agent(self):
        """The general agent has tools and private data; a lead's email must not reach it."""
        assert not hasattr(queue, "execute_trigger_run")
        assert not hasattr(queue, "build_trigger_prompt")

    @pytest.mark.asyncio
    async def test_the_newest_email_with_a_shared_copy_names_the_thread(self, monkeypatch):
        first = await enqueue(thread_id="T1")
        await enqueue(thread_id="T1")  # no copy yet: the shared mailbox can lag

        async def only_first(message_id):
            return SharedCopy("m", "thread-of-first", "<r@z>") if message_id == first else None

        monkeypatch.setattr(queue, "find_shared_copy", only_first)
        await queue.process_zillow_email_queue()

        assert queue.handle_thread.await_args.args == ("thread-of-first",)

    @pytest.mark.asyncio
    async def test_no_shared_copy_yet_retries_the_batch(self, monkeypatch):
        message_id = await enqueue(thread_id="T1")
        monkeypatch.setattr(queue, "find_shared_copy", AsyncMock(return_value=None))

        await queue.process_zillow_email_queue()

        queue.handle_thread.assert_not_called()
        job = (await rows())[message_id]
        assert job.state == "pending" and job.attempts == 1
        assert "shared mailbox" in job.last_error

    @pytest.mark.asyncio
    async def test_gmail_failure_during_lookup_retries_the_batch(self, monkeypatch):
        message_id = await enqueue(thread_id="T1")
        monkeypatch.setattr(
            queue, "find_shared_copy", AsyncMock(side_effect=RuntimeError("gmail down"))
        )

        await queue.process_zillow_email_queue()

        queue.handle_thread.assert_not_called()
        job = (await rows())[message_id]
        assert job.state == "pending" and job.attempts == 1
        assert "gmail down" in job.last_error

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad_outcome",
        [None, Handled(persisted=False, action="reply"), RuntimeError("gmail down")],
        ids=["thread not found", "not saved", "unexpected error"],
    )
    async def test_failed_run_is_retried_later_not_dropped(self, bad_outcome):
        """The old in-memory trigger lost the lead on any failure."""
        if isinstance(bad_outcome, Exception):
            queue.handle_thread.side_effect = bad_outcome
        else:
            queue.handle_thread.return_value = bad_outcome
        message_id = await enqueue(thread_id="T1")
        await queue.process_zillow_email_queue()

        row = (await rows())[message_id]
        assert row.state == "pending"
        assert row.attempts == 1
        assert row.last_error
        assert row.next_attempt_at > datetime.now(UTC) + timedelta(minutes=1)  # backoff

        # Recovers on the retry.
        queue.handle_thread.side_effect = None
        queue.handle_thread.return_value = OK
        claim = await queue.claim_next_thread(now=later(minutes=3))
        await queue.process_thread(claim)
        row = (await rows())[message_id]
        assert (row.state, row.attempts, row.last_error) == ("done", 2, None)

    @pytest.mark.asyncio
    async def test_run_that_always_fails_is_parked_after_max_attempts(self):
        queue.handle_thread.return_value = None
        message_id = await enqueue(thread_id="T1")
        for attempt in range(queue.MAX_ATTEMPTS):
            claim = await queue.claim_next_thread(now=later(hours=attempt))
            await queue.process_thread(claim)

        assert (await rows())[message_id].state == "failed"
        assert await queue.claim_next_thread(now=later(hours=10)) is None
        assert queue.handle_thread.await_count == queue.MAX_ATTEMPTS

    @pytest.mark.asyncio
    async def test_a_new_email_does_not_inherit_an_old_batchs_failures(self):
        """A lead's fresh message must get its own three attempts, not be
        parked alongside an older batch that has just used its last one."""
        queue.handle_thread.return_value = None  # every run crashes
        old = await enqueue(thread_id="T1")
        for attempt in range(queue.MAX_ATTEMPTS - 1):
            await queue.process_thread(await queue.claim_next_thread(now=later(hours=attempt)))
        fresh = await enqueue(thread_id="T1")

        last_try = await queue.claim_next_thread(now=later(hours=5))
        assert [e.message_id for e in last_try.emails] == [old]
        await queue.process_thread(last_try)

        state = await rows()
        assert (state[old].state, state[old].attempts) == ("failed", queue.MAX_ATTEMPTS)
        assert (state[fresh].state, state[fresh].attempts) == ("pending", 0)

        first_try = await queue.claim_next_thread(now=later(hours=6))
        assert [e.message_id for e in first_try.emails] == [fresh]
        assert first_try.attempt == 1

    @pytest.mark.asyncio
    async def test_retry_after_a_saved_run_does_not_run_the_agent_again(self, monkeypatch):
        """Worker died after the conversation was saved but before the jobs
        were marked done. Running again would draft or send a second reply."""
        monkeypatch.setattr(queue, "_already_completed", AsyncMock(return_value=True))
        message_id = await enqueue(thread_id="T1")
        await queue.process_zillow_email_queue()

        queue.handle_thread.assert_not_called()
        assert (await rows())[message_id].state == "done"

    @pytest.mark.asyncio
    async def test_email_arriving_mid_run_gets_its_own_later_run(self):
        first = await enqueue(thread_id="T1")
        claim = await queue.claim_next_thread()
        late = await enqueue(thread_id="T1")  # lands while the agent is working
        await queue.process_thread(claim)

        state = await rows()
        assert (state[first].state, state[late].state) == ("done", "pending")
        follow_up = await queue.claim_next_thread()
        assert [e.message_id for e in follow_up.emails] == [late]
        assert follow_up.conversation_id != claim.conversation_id

    @pytest.mark.asyncio
    async def test_worker_does_nothing_while_automation_is_off(self, monkeypatch):
        message_id = await enqueue(thread_id="T1")
        monkeypatch.setattr(queue, "is_sernia_ai_enabled", AsyncMock(return_value=False))
        await queue.process_zillow_email_queue()
        queue.handle_thread.assert_not_called()
        assert (await rows())[message_id].state == "pending"


class TestAlreadyCompleted:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("conversation", "expected"),
        [
            (None, False),
            (SimpleNamespace(metadata_={"trigger_source": "zillow_email_event"}), True),
            (SimpleNamespace(metadata_=None), True),
            (SimpleNamespace(metadata_={"partial": True, "error": True}), False),
        ],
        ids=["never saved", "saved in full", "saved, no metadata", "partial from a crash"],
    )
    async def test_only_a_fully_saved_conversation_counts(
        self, monkeypatch, conversation, expected
    ):
        monkeypatch.undo()  # use the real _already_completed
        monkeypatch.setattr(queue, "get_agent_conversation", AsyncMock(return_value=conversation))
        assert await queue._already_completed("zillow-T1-1") is expected


class TestWakeUp:
    """The worker runs when work is due (apscheduler_service/wakeups.py). Each
    test names what a wrong due time would cause: a lead answered late, or a
    worker that wakes every few seconds with nothing it may take."""

    @pytest.mark.asyncio
    async def test_an_email_is_due_when_its_batching_wait_ends(self, monkeypatch):
        monkeypatch.setattr(
            queue,
            "get_zillow_email_config",
            AsyncMock(return_value={"debounce_seconds": 300, "require_approval": True}),
        )
        await enqueue("m1")
        due = await queue.next_due_at()
        assert abs(due - later(seconds=300)) < timedelta(seconds=5)

    @pytest.mark.asyncio
    async def test_nothing_waiting_means_no_wake_up(self):
        assert await queue.next_due_at() is None
        await enqueue("m1")
        await queue.process_zillow_email_queue()
        assert (await rows())["m1"].state == "done"
        assert await queue.next_due_at() is None

    @pytest.mark.asyncio
    async def test_no_wake_up_while_automation_is_off(self, monkeypatch):
        await enqueue("m1")
        monkeypatch.setattr(queue, "is_sernia_ai_enabled", AsyncMock(return_value=False))
        assert await queue.next_due_at() is None

    @pytest.mark.asyncio
    async def test_a_thread_being_worked_on_is_due_when_its_lease_ends(self):
        """A thread with a live lease cannot be claimed, so "due now" would make
        the worker wake every few seconds for the length of the run."""
        await enqueue("m1", thread_id="T1")
        claim = await queue.claim_next_thread()
        await enqueue("m2", thread_id="T1")  # due at once, but its thread is busy
        due = await queue.next_due_at()
        assert abs(due - (datetime.now(UTC) + queue.LEASE)) < timedelta(seconds=5)
        await queue.complete_thread(claim)
        assert await queue.next_due_at() <= datetime.now(UTC)  # now m2 can go

    @pytest.mark.asyncio
    async def test_another_thread_is_not_held_up_by_a_lease(self):
        await enqueue("m1", thread_id="T1")
        await queue.claim_next_thread()
        await enqueue("m2", thread_id="T2")
        assert await queue.next_due_at() <= datetime.now(UTC)

    @pytest.mark.asyncio
    async def test_a_failed_run_is_due_at_its_retry(self):
        await enqueue("m1")
        claim = await queue.claim_next_thread()
        await queue.fail_thread(claim, "boom")
        due = await queue.next_due_at()
        assert abs(due - later(seconds=queue.RETRY_BASE.total_seconds())) < timedelta(seconds=5)

    @pytest.mark.asyncio
    async def test_a_dead_workers_thread_is_due_when_its_lease_runs_out(self):
        await enqueue("m1")
        await queue.claim_next_thread()  # and the worker dies
        due = await queue.next_due_at()
        assert abs(due - (datetime.now(UTC) + queue.LEASE)) < timedelta(seconds=5)

    def test_due_times_follow_the_claims_head_batch(self):
        """A batch being retried keeps its time; a newer email in the thread waits
        behind it rather than making the thread due sooner."""
        now = datetime.now(UTC)

        def row(id_, state="pending", conversation_id=None, at=now, **values):
            return SimpleNamespace(
                id=id_,
                thread_id="T1",
                state=state,
                conversation_id=conversation_id,
                next_attempt_at=at,
                lease_until=values.get("lease_until"),
                expires_at=values.get("expires_at", now + timedelta(hours=1)),
                attempts=values.get("attempts", 0),
            )

        retrying = row(1, conversation_id="zillow-T1-1", at=now + timedelta(minutes=4))
        newer = row(2, at=now + timedelta(minutes=1))
        assert queue.earliest_due([retrying, newer], now) == now + timedelta(minutes=4)
        assert queue.earliest_due([], now) is None
        # The head batch expired: the claim expires it now, and the next batch heads.
        expired = row(
            1,
            conversation_id="zillow-T1-1",
            at=now + timedelta(minutes=4),
            expires_at=now - timedelta(seconds=1),
        )
        assert queue.earliest_due([expired, newer], now) == now
        assert queue.earliest_due([newer], now) == now + timedelta(minutes=1)
        out_of_attempts = row(
            1,
            conversation_id="zillow-T1-1",
            at=now + timedelta(minutes=4),
            attempts=queue.MAX_ATTEMPTS,
        )
        assert queue.earliest_due([out_of_attempts], now) == now

    @pytest.mark.asyncio
    async def test_queuing_an_email_sets_the_wake_up(self, monkeypatch):
        wake = AsyncMock()
        monkeypatch.setattr(queue.wakeups, "wake", wake)
        await enqueue("m1")
        wake.assert_awaited_once_with(queue.JOB_ID)
        await enqueue("m1")  # a redelivery queues nothing and sets nothing
        wake.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_each_run_sets_the_next_wake_up(self, monkeypatch):
        await enqueue("m1")
        wake = AsyncMock()
        monkeypatch.setattr(queue.wakeups, "wake", wake)
        await queue.process_zillow_email_queue()
        wake.assert_awaited_once()
        assert wake.await_args.args == (queue.JOB_ID,)
        assert wake.await_args.kwargs["min_delay"] == queue.wakeups.RERUN_GAP

    @pytest.mark.asyncio
    async def test_a_run_while_automation_is_off_still_sets_the_wake_up(self, monkeypatch):
        """It reads "nothing due" then, so the queue goes idle instead of spinning."""
        monkeypatch.setattr(queue, "is_sernia_ai_enabled", AsyncMock(return_value=False))
        wake = AsyncMock()
        monkeypatch.setattr(queue.wakeups, "wake", wake)
        await queue.process_zillow_email_queue()
        wake.assert_awaited_once()
