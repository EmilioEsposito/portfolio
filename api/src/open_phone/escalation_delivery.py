"""Durable, per-recipient Twilio dispatch. Acceptance never means human receipt.

The database fences workers, not the provider: after an ambiguous POST we only
reconcile. Studio has no documented create-execution idempotency key.

Retries run on the queue's wake-up job (``apscheduler_service/wakeups.py``),
not a poll. The first attempt runs at once: the webhook's ``BackgroundTasks``
(``process_request``) or the caller of ``dispatch``. Before it, a backstop
wake-up is set ``BACKSTOP`` out, in case the process dies before the attempt
takes its lease. After every attempt the wake-up is moved to the earliest
``next_attempt_at`` still waiting, or a live lease's end (``next_due_at``).
"""

import asyncio
import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from uuid import uuid4

import httpx
import logfire
from pydantic import BaseModel, Field
from sernia_mcp.clients.tls import observe_tls
from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.apscheduler_service import wakeups
from api.src.apscheduler_service.tracing import scheduled_job
from api.src.contact.models import Contact
from api.src.contact.service import get_contact_by_slug
from api.src.database.database import AsyncSessionFactory
from api.src.open_phone.models import EscalationAttempt, EscalationDelivery, EscalationRequest
from api.src.open_phone.rate_limit import CONNECT_ERRORS
from api.src.schedulers.job_info import JobInfo

JOB_ID = "escalation-outbox"
MAX_SEND_ATTEMPTS = 5
LEASE_SECONDS = 120
# The wake-up set before a first attempt, as a backstop: a process that dies
# before the attempt takes its lease is retried this soon. One that dies after
# is retried when the lease ends.
BACKSTOP = timedelta(seconds=15)
EXPIRY_MINUTES = 10
# Hard cap: one call per phone number in this window, whatever the source.
# Texts sent in a burst are separate requests; without this cap each one
# called again as soon as the previous call ended.
CALL_COOLDOWN = timedelta(minutes=30)
# Attempt outcomes where a call may have reached the phone.
CALL_PLACED = ("sending", "accepted", "unknown")
TERMINAL = {"accepted", "failed", "manual", "duplicate", "suppressed"}
SMS_WAITING = ("pending", "retry", "sending")
SID_PATTERN = re.compile(r"FN[0-9a-fA-F]{32}\Z")


def utcnow() -> datetime:
    return datetime.now(UTC)


def identity(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class DeliveryReport(BaseModel):
    request_id: str
    recipients: dict[str, str]
    staff_sms: dict[str, str] = Field(default_factory=dict)

    @property
    def accepted(self) -> int:
        return sum(state == "accepted" for state in self.recipients.values())


@dataclass
class Outcome:
    state: str
    reason: str | None = None
    sid: str | None = None
    conflict_sid: str | None = None
    retry_after: float = 15
    http_status: int | None = None
    provider_code: int | None = None
    staff_sms: str | None = None


async def enqueue_assessment(session: AsyncSession, event: dict) -> str:
    """Caller commits this together with the unique incoming webhook record."""
    message_id = (event.get("event_data") or {}).get("data", {}).get("object", {}).get("id")
    source_key = f"quo-message:{message_id}" if message_id else f"quo-event:{event['event_id']}"
    request_id = identity(source_key)
    now = utcnow()
    # The payload includes datetime values outside event_data.
    payload = json.loads(json.dumps(event, default=lambda v: v.isoformat()))
    await session.execute(
        insert(EscalationRequest)
        .values(
            id=request_id,
            source_key=source_key,
            event_payload=payload,
            state="pending",
            attempts=0,
            created_at=now,
            expires_at=now + timedelta(minutes=EXPIRY_MINUTES),
            next_attempt_at=now,
        )
        .on_conflict_do_nothing(index_elements=["id"])
    )
    return request_id


async def add_recipients(
    session: AsyncSession, request_id: str, numbers: list[str] | None = None
) -> None:
    from api.src.open_phone.escalate import DEFAULT_ESCALATION_CONTACT_SLUGS

    # Default contact slugs are durable work items too: a missing lookup must not
    # silently drop one person. Phone numbers freeze on the first successful lookup.
    recipients = (
        [(f"phone:{n}", n) for n in dict.fromkeys(numbers)]
        if numbers
        else [(f"slug:{slug}", None) for slug in DEFAULT_ESCALATION_CONTACT_SLUGS]
    )
    for key, number in recipients:
        await session.execute(
            insert(EscalationDelivery)
            .values(
                id=identity(f"{request_id}:{key}"),
                request_id=request_id,
                recipient_key=key,
                recipient=number,
                state="pending",
                attempts=0,
                next_attempt_at=utcnow(),
            )
            .on_conflict_do_nothing(index_elements=["id"])
        )


async def dispatch(
    message: str, *, source_key: str, numbers: list[str] | None = None
) -> DeliveryReport:
    if not source_key:
        raise ValueError("Escalation requires a stable source key")
    request_id, now = identity(source_key), utcnow()
    async with AsyncSessionFactory() as session, session.begin():
        created = (
            await session.execute(
                insert(EscalationRequest)
                .values(
                    id=request_id,
                    source_key=source_key,
                    message_text=message,
                    state="ready",
                    attempts=0,
                    created_at=now,
                    expires_at=now + timedelta(minutes=EXPIRY_MINUTES),
                    next_attempt_at=now,
                )
                .on_conflict_do_nothing(index_elements=["id"])
                .returning(EscalationRequest.id)
            )
        ).scalar_one_or_none()
        if created:
            await add_recipients(session, request_id, numbers)
    await set_backstop()
    try:
        await process_deliveries(request_id)
    finally:
        await wakeups.wake(JOB_ID)
    return await report(request_id)


async def set_backstop() -> None:
    """Before a first attempt, once its rows are committed: make sure the
    wake-up runs within ``BACKSTOP`` if nothing else moves it."""
    await wakeups.wake(JOB_ID, min_delay=BACKSTOP)


async def report(request_id: str) -> DeliveryReport:
    async with AsyncSessionFactory() as session:
        rows = (
            await session.scalars(
                select(EscalationDelivery).where(EscalationDelivery.request_id == request_id)
            )
        ).all()
    return DeliveryReport(
        request_id=request_id,
        recipients={r.recipient_key: r.state for r in rows},
        staff_sms={r.recipient_key: r.sms_state for r in rows if r.sms_state},
    )


async def process_request(request_id: str) -> None:
    """Recoverable assessment; no provider side effect until the decision is committed.

    Afterwards the wake-up is moved for whatever it left due later: a retry of
    the assessment, or of a call. Inside the wake-up's own run that waits for
    the run's end.
    """
    try:
        await _assess_and_deliver(request_id)
    finally:
        await wakeups.wake(JOB_ID)


async def _assess_and_deliver(request_id: str) -> None:
    from api.src.open_phone.escalate import ai_assess_for_escalation, never_escalate_from_numbers

    token, now = str(uuid4()), utcnow()
    async with AsyncSessionFactory() as session, session.begin():
        row = await session.scalar(
            select(EscalationRequest).where(EscalationRequest.id == request_id).with_for_update()
        )
        if not row or row.state not in {"pending", "assessing"} or row.next_attempt_at > now:
            return
        if row.lease_until and row.lease_until > now:
            return
        if row.expires_at <= now or row.attempts >= 3:
            row.state = "manual"
            row.lease_token = row.lease_until = None
            logfire.error("Escalation assessment requires attention", request_id=request_id)
            return
        row.state, row.lease_token = "assessing", token
        row.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        row.attempts += 1
        event = row.event_payload
    try:
        if event.get("from_number") in never_escalate_from_numbers:
            should_escalate = False
        else:
            should_escalate, _ = await ai_assess_for_escalation(event)
        async with AsyncSessionFactory() as session, session.begin():
            row = await session.scalar(
                select(EscalationRequest)
                .where(EscalationRequest.id == request_id, EscalationRequest.lease_token == token)
                .with_for_update()
            )
            if not row:
                return
            row.state = "ready" if should_escalate else "skipped"
            row.lease_token = row.lease_until = None
            if should_escalate:
                row.message_text = (
                    f"URGENT! {event.get('from_number')} said: {event.get('message_text')}"
                )
                await add_recipients(session, request_id)
        if should_escalate:
            await process_deliveries(request_id)
    except Exception as exc:
        async with AsyncSessionFactory() as session, session.begin():
            await session.execute(
                update(EscalationRequest)
                .where(EscalationRequest.id == request_id, EscalationRequest.lease_token == token)
                .values(
                    state="pending",
                    lease_token=None,
                    lease_until=None,
                    next_attempt_at=utcnow() + timedelta(seconds=30),
                    last_error=type(exc).__name__,
                )
            )
        logfire.warn(
            "Escalation assessment will retry", request_id=request_id, error_type=type(exc).__name__
        )


class StudioClient:
    def __init__(self, client: httpx.AsyncClient, flow: str, from_number: str):
        self.client, self.flow, self.from_number = client, flow, from_number
        self.base = f"https://studio.twilio.com/v2/Flows/{flow}/Executions"

    async def execution(self, sid: str) -> dict:
        if not SID_PATTERN.fullmatch(sid):
            raise ValueError("Invalid execution SID")
        with observe_tls("twilio_studio"):
            response = await self.client.get(f"{self.base}/{sid}")
        response.raise_for_status()
        return response.json()

    async def matches(self, sid: str, delivery: EscalationDelivery) -> bool:
        with observe_tls("twilio_studio"):
            response = await self.client.get(f"{self.base}/{sid}/Context")
        response.raise_for_status()
        ctx = response.json().get("context", {})
        flow = ctx.get("flow", {})
        return (
            ctx.get("contact", {}).get("channel", {}).get("address") == delivery.recipient
            and flow.get("channel", {}).get("address") == self.from_number
            and flow.get("flow_sid") == self.flow
            and flow.get("data", {}).get("escalation_delivery_id") == delivery.id
        )

    async def check_conflict(self, delivery: EscalationDelivery, sid: str) -> Outcome:
        execution = await self.execution(sid)
        if (
            execution.get("contact_channel_address") != delivery.recipient
            or execution.get("flow_sid") != self.flow
        ):
            return Outcome("unknown", "conflict_identity_mismatch")
        if await self.matches(sid, delivery):
            return Outcome("accepted", sid=sid)
        if execution.get("status") == "ended":
            return Outcome("retry", "previous_execution_ended")
        if execution.get("status") == "active":
            return Outcome("blocked", "recipient_busy", conflict_sid=sid)
        return Outcome("unknown", "unexpected_execution_status")

    async def reconcile(self, delivery: EscalationDelivery, request: EscalationRequest) -> Outcome:
        # A bounded listing can prove a match, never prove absence. Do not POST
        # after a negative search, including when the prior execution has ended.
        with observe_tls("twilio_studio"):
            response = await self.client.get(
                self.base,
                params={
                    "DateCreatedFrom": (request.created_at - timedelta(minutes=2))
                    .replace(microsecond=0)
                    .isoformat(),
                    "PageSize": 100,
                },
            )
        response.raise_for_status()
        for execution in response.json().get("executions", []):
            sid = execution.get("sid", "")
            if (
                execution.get("contact_channel_address") == delivery.recipient
                and SID_PATTERN.fullmatch(sid)
                and await self.matches(sid, delivery)
            ):
                return Outcome("accepted", sid=sid)
        return Outcome("unknown", "acceptance_not_verified", retry_after=30)

    async def send(self, delivery: EscalationDelivery, request: EscalationRequest) -> Outcome:
        try:
            with observe_tls("twilio_studio"):
                response = await self.client.post(
                    self.base,
                    data={
                        "To": delivery.recipient,
                        "From": self.from_number,
                        "Parameters": json.dumps(
                            {
                                "message_text": f"{request.message_text}\nIncident ID: {request.id[:12]}",
                                "escalation_delivery_id": delivery.id,
                            }
                        ),
                    },
                )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            return Outcome("retry", type(exc).__name__)
        except httpx.HTTPError as exc:
            return Outcome("unknown", type(exc).__name__)
        try:
            data = response.json()
        except ValueError, TypeError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        status, code = response.status_code, data.get("code")
        code = code if isinstance(code, int) else None
        if status == 201 and SID_PATTERN.fullmatch(data.get("sid", "")):
            return Outcome("accepted", sid=data["sid"], http_status=status)
        if status == 409 and code == 20409:
            sid = data.get("details", {}).get("conflicting_execution_sid", "")
            if SID_PATTERN.fullmatch(sid):
                # Persist the known rejection before reconciliation; failure of
                # a GET must not turn this rejected POST into a resend.
                return Outcome(
                    "blocked",
                    "recipient_busy",
                    conflict_sid=sid,
                    http_status=status,
                    provider_code=code,
                )
        if status == 429:
            try:
                delay = max(15, min(float(response.headers.get("Retry-After", "15")), 600))
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(response.headers["Retry-After"])
                    delay = max(15, (retry_at - utcnow()).total_seconds())
                except ValueError, KeyError, TypeError:
                    delay = 30
            return Outcome(
                "retry", "rate_limited", retry_after=delay, http_status=status, provider_code=code
            )
        if 400 <= status < 500 and status != 408:
            return Outcome("failed", "provider_rejected", http_status=status, provider_code=code)
        return Outcome(
            "unknown", "ambiguous_provider_response", http_status=status, provider_code=code
        )


async def recent_call(
    session: AsyncSession, delivery: EscalationDelivery
) -> EscalationRequest | None:
    """The request that may have called this number within the cooldown.

    Runs inside the claim transaction just before a send. The advisory lock is
    per phone number and held until that transaction commits, so two requests
    for the same number cannot both pass this check and both call.
    """
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(f"escalation-call:{delivery.recipient}")))
    )
    return await session.scalar(
        select(EscalationRequest)
        .join(EscalationDelivery, EscalationDelivery.request_id == EscalationRequest.id)
        .join(EscalationAttempt, EscalationAttempt.delivery_id == EscalationDelivery.id)
        .where(
            EscalationDelivery.recipient == delivery.recipient,
            EscalationDelivery.id != delivery.id,
            EscalationAttempt.started_at > utcnow() - CALL_COOLDOWN,
            EscalationAttempt.outcome.in_(CALL_PLACED),
        )
        .order_by(EscalationAttempt.started_at.desc())
        .limit(1)
    )


def _incident(request: EscalationRequest) -> str | None:
    """A burst from one sender in one thread is one incident for this call window."""
    if request.event_payload:
        sender = request.event_payload.get("from_number")
        conversation = request.event_payload.get("conversation_id") or ""
        if isinstance(sender, str) and re.fullmatch(r"\+[1-9][0-9]{7,14}", sender):
            return f"quo:{sender}:{conversation}"
    elif request.source_key.startswith("agent:"):
        conversation, _, tool_call = request.source_key.removeprefix("agent:").rpartition(":")
        if conversation.strip() and tool_call.strip():
            return f"agent:{conversation}"
    return None


def _staff_recipient(row: EscalationDelivery) -> bool:
    from api.src.open_phone.escalate import DEFAULT_ESCALATION_CONTACT_SLUGS

    # Only the existing escalation contacts, at their frozen numbers. Never
    # send to a caller-supplied destination, even if it looks like a staff number.
    return row.recipient_key in {
        f"slug:{slug}" for slug in DEFAULT_ESCALATION_CONTACT_SLUGS
    } and bool(re.fullmatch(r"\+1[0-9]{10}", row.recipient or ""))


async def _suppress_call(
    session: AsyncSession,
    row: EscalationDelivery,
    request: EscalationRequest,
    prior: EscalationRequest,
) -> Outcome:
    """Record suppression and reserve a distinct incident under the same per-phone lock."""
    row.state = "suppressed"
    row.lease_token = row.lease_until = None
    row.last_error = "recipient_called_recently"
    if _staff_recipient(row):
        incident, previous = _incident(request), _incident(prior)
        if not incident or not previous:
            row.sms_state, row.last_error = "manual", "incident_identity_unavailable"
        elif incident != previous:
            key = identity(f"{prior.id}:{row.recipient}:{incident}")
            exists = await session.scalar(
                select(EscalationDelivery.id).where(EscalationDelivery.sms_key == key)
            )
            if not exists:
                row.sms_key, row.sms_state = key, "pending"
                row.next_attempt_at = utcnow()
    return Outcome("suppressed", row.last_error, staff_sms=row.sms_state)


async def _send_staff_sms(row: EscalationDelivery, request: EscalationRequest) -> Outcome:
    from api.src.open_phone.service import send_message
    from api.src.sernia_ai.config import QUO_SERNIA_AI_PHONE_ID

    # Keep a single bounded text. No model supplies recipients or a sender.
    text = " ".join((request.message_text or "").split())
    if len(text) > 600:
        text = text[:600] + "… [report shortened]"
    try:
        async with asyncio.timeout(45):
            response = await send_message(
                message=f"Emergency report {request.id[:12]} (call limit active). Check now.\n{text}",
                to_phone_number=row.recipient,
                from_phone_number=QUO_SERNIA_AI_PHONE_ID,
            )
    except CONNECT_ERRORS:
        return Outcome("retry", "sms_connection_failed")
    except Exception:
        return Outcome("unknown", "sms_send_uncertain")
    status = response.status_code
    if status == 429:
        return Outcome("retry", "sms_rate_limited", http_status=status)
    if 400 <= status < 500 and status != 408:
        return Outcome("failed", "sms_rejected", http_status=status)
    if status in (200, 201, 202):
        try:
            data = response.json()["data"]
            message_id = data["id"]
            if isinstance(message_id, str) and re.fullmatch(r"AC[A-Za-z0-9]+", message_id):
                if data.get("status") in ("failed", "undelivered"):
                    return Outcome(
                        "failed", "sms_not_delivered", sid=message_id, http_status=status
                    )
                return Outcome("accepted", sid=message_id, http_status=status)
        except ValueError, KeyError, TypeError:
            pass
    return Outcome("unknown", "sms_send_uncertain", http_status=status)


async def process_staff_sms(delivery_id: str) -> None:
    """One durable attempt. A lost response never authorizes another text."""
    token, now = str(uuid4()), utcnow()
    async with AsyncSessionFactory() as session, session.begin():
        row = await session.scalar(
            select(EscalationDelivery)
            .where(
                EscalationDelivery.id == delivery_id,
                EscalationDelivery.state == "suppressed",
                EscalationDelivery.sms_state.in_(SMS_WAITING),
            )
            .with_for_update()
        )
        if not row or row.next_attempt_at > now or (row.lease_until and row.lease_until > now):
            return
        request = await session.get(EscalationRequest, row.request_id)
        if row.sms_state == "sending":
            await session.execute(
                update(EscalationAttempt)
                .where(EscalationAttempt.id == row.lease_token)
                .values(outcome="sms_unknown", finished_at=now)
            )
            row.sms_state, row.last_error = "unknown", "sms_send_interrupted"
        elif request.expires_at <= now or (row.sms_attempts or 0) >= MAX_SEND_ATTEMPTS:
            row.sms_state, row.last_error = "manual", "sms_retry_exhausted"
        elif (
            not _staff_recipient(row)
            or not row.sms_key
            or not _incident(request)
            or os.getenv("RAILWAY_ENVIRONMENT_NAME") != "production"
            or not await session.scalar(
                select(Contact.id).where(
                    Contact.slug == row.recipient_key.removeprefix("slug:"),
                    Contact.phone_number == row.recipient,
                )
            )
        ):
            row.sms_state, row.last_error = "manual", "sms_not_permitted"
        if row.sms_state in {"manual", "unknown"}:
            row.lease_token = row.lease_until = None
            logfire.error(
                "Emergency staff SMS requires attention",
                request_id=row.request_id,
                delivery_id=row.id,
                reason=row.last_error,
            )
            return
        row.sms_state, row.sms_attempts = "sending", (row.sms_attempts or 0) + 1
        row.lease_token, row.lease_until = token, now + timedelta(seconds=LEASE_SECONDS)
        session.add(
            EscalationAttempt(id=token, delivery_id=row.id, started_at=now, outcome="sms_sending")
        )

    outcome = await _send_staff_sms(row, request)
    async with AsyncSessionFactory() as session, session.begin():
        owned = await session.scalar(
            select(EscalationDelivery)
            .where(EscalationDelivery.id == row.id, EscalationDelivery.lease_token == token)
            .with_for_update()
        )
        if not owned:
            return
        owned.sms_state, owned.sms_message_id = outcome.state, outcome.sid
        owned.last_error = outcome.reason or "recipient_called_recently"
        owned.lease_until = owned.lease_token = None
        delay = min(120, 15 * 2 ** (row.sms_attempts - 1))
        owned.next_attempt_at = min(utcnow() + timedelta(seconds=delay), request.expires_at)
        await session.execute(
            update(EscalationAttempt)
            .where(EscalationAttempt.id == token)
            .values(
                finished_at=utcnow(),
                outcome=f"sms_{outcome.state}",
                http_status=outcome.http_status,
            )
        )
    logger = logfire.error if outcome.state in {"failed", "unknown"} else logfire.info
    logger(
        "Emergency staff SMS outcome",
        request_id=row.request_id,
        delivery_id=row.id,
        state=outcome.state,
        reason=outcome.reason,
    )


async def process_delivery(delivery_id: str, studio: StudioClient) -> None:
    token, now = str(uuid4()), utcnow()
    async with AsyncSessionFactory() as session, session.begin():
        row = await session.scalar(
            select(EscalationDelivery).where(EscalationDelivery.id == delivery_id).with_for_update()
        )
        if not row or row.state in TERMINAL or row.next_attempt_at > now:
            return
        if row.lease_until and row.lease_until > now:
            return
        request = await session.get(EscalationRequest, row.request_id)
        # A crashed/stalled sender may have reached Twilio. Never reclaim as pending.
        if row.state == "sending":
            await session.execute(
                update(EscalationAttempt)
                .where(
                    EscalationAttempt.id == row.lease_token, EscalationAttempt.outcome == "sending"
                )
                .values(outcome="unknown", finished_at=now)
            )
            row.state, row.last_error = "unknown", "interrupted_send"
        if request.expires_at <= now:
            row.state, row.last_error = "manual", "delivery_deadline_exceeded"
            row.lease_token = row.lease_until = None
            logfire.error(
                "Escalation delivery requires attention",
                request_id=row.request_id,
                delivery_id=row.id,
                recipient_suffix=(row.recipient or "")[-4:],
                reason=row.last_error,
            )
            return
        row.lease_token, row.lease_until = token, now + timedelta(seconds=LEASE_SECONDS)

    outcome = None
    try:
        async with asyncio.timeout(45):
            if not row.recipient:
                contact = await get_contact_by_slug(row.recipient_key.removeprefix("slug:"))
                number = contact.phone_number if contact else None
                if not number:
                    outcome = Outcome("retry", "recipient_unavailable", retry_after=30)
                else:
                    async with AsyncSessionFactory() as session, session.begin():
                        # Serialize number freezing within this request so two contact
                        # slugs resolving to the same phone cannot both send.
                        await session.scalar(
                            select(EscalationRequest)
                            .where(EscalationRequest.id == row.request_id)
                            .with_for_update()
                        )
                        duplicate = await session.scalar(
                            select(EscalationDelivery.id)
                            .where(
                                EscalationDelivery.request_id == row.request_id,
                                EscalationDelivery.recipient == number,
                                EscalationDelivery.id != row.id,
                            )
                            .limit(1)
                        )
                        if duplicate:
                            outcome = Outcome("duplicate", "recipient_already_queued")
                        frozen = (
                            await session.execute(
                                update(EscalationDelivery)
                                .where(
                                    EscalationDelivery.id == row.id,
                                    EscalationDelivery.lease_token == token,
                                )
                                .values(recipient=None if duplicate else number)
                            )
                        ).rowcount
                    if not frozen:
                        return
                    row.recipient = number
            if outcome is None and row.state == "unknown":
                outcome = await studio.reconcile(row, request)
            elif outcome is None and row.conflict_sid:
                outcome = await studio.check_conflict(row, row.conflict_sid)
            if outcome is None:
                if row.attempts >= MAX_SEND_ATTEMPTS:
                    outcome = Outcome("manual", "retry_limit_exceeded")
                else:
                    # Fence again immediately before the irreversible boundary:
                    # contact lookup / preflight may have outlived this lease.
                    async with AsyncSessionFactory() as session, session.begin():
                        claimed = await session.scalar(
                            select(EscalationDelivery)
                            .where(
                                EscalationDelivery.id == row.id,
                                EscalationDelivery.lease_token == token,
                                EscalationDelivery.lease_until > utcnow(),
                                EscalationDelivery.state.in_(["pending", "retry"]),
                            )
                            .with_for_update()
                        )
                        if not claimed:
                            return
                        current_request = await session.get(EscalationRequest, row.request_id)
                        if current_request.expires_at <= utcnow():
                            outcome = Outcome("manual", "delivery_deadline_exceeded")
                        elif prior := await recent_call(session, claimed):
                            outcome = await _suppress_call(session, claimed, current_request, prior)
                        else:
                            claimed.state = "sending"
                            claimed.attempts += 1
                            session.add(
                                EscalationAttempt(
                                    id=token,
                                    delivery_id=row.id,
                                    started_at=utcnow(),
                                    outcome="sending",
                                )
                            )
                    if outcome is None:
                        row.attempts += 1
                        row.state = "sending"
                        outcome = await studio.send(row, request)

    except Exception as exc:
        # Only pre-send/read failures are safe to retry. Once sending or unknown,
        # an unexpected exception must preserve uncertainty.
        state = (
            "unknown"
            if row.state in {"sending", "unknown"}
            else "blocked"
            if row.conflict_sid
            else "retry"
        )
        outcome = Outcome(state, type(exc).__name__, conflict_sid=row.conflict_sid, retry_after=30)

    if outcome.state == "suppressed":
        # The claim transaction has committed the cap and any pending text
        # together. A concurrent wake-up will use the same SMS lease.
        logger = logfire.error if outcome.staff_sms else logfire.info
        logger(
            "Emergency call suppressed",
            request_id=row.request_id,
            delivery_id=row.id,
            staff_sms=outcome.staff_sms,
            reason=outcome.reason,
        )
        if outcome.staff_sms == "pending":
            await process_staff_sms(row.id)
        return

    async with AsyncSessionFactory() as session, session.begin():
        owned = await session.scalar(
            select(EscalationDelivery)
            .where(EscalationDelivery.id == row.id, EscalationDelivery.lease_token == token)
            .with_for_update()
        )
        if not owned:
            return
        owned.state, owned.last_error = outcome.state, outcome.reason
        owned.execution_sid, owned.conflict_sid = outcome.sid, outcome.conflict_sid
        owned.lease_token = owned.lease_until = None
        delay = max(outcome.retry_after, min(120, 15 * 2 ** max(0, row.attempts - 1)))
        # Wake at expiry even when Retry-After extends beyond the lifetime.
        # This wake marks manual; it never sends before the provider retry time.
        owned.next_attempt_at = min(utcnow() + timedelta(seconds=delay), request.expires_at)
        await session.execute(
            update(EscalationAttempt)
            .where(EscalationAttempt.id == token)
            .values(
                finished_at=utcnow(),
                outcome=outcome.state,
                http_status=outcome.http_status,
                provider_code=outcome.provider_code,
                execution_sid=outcome.sid or outcome.conflict_sid,
            )
        )
    logger = (
        logfire.error
        if outcome.state in {"failed", "manual"}
        else logfire.warn
        if outcome.state == "unknown"
        else logfire.info
    )
    logger(
        "Escalation delivery outcome",
        request_id=row.request_id,
        delivery_id=row.id,
        recipient_suffix=(row.recipient or "")[-4:],
        state=outcome.state,
        reason=outcome.reason,
        execution_sid=outcome.sid,
        conflict_sid=outcome.conflict_sid,
    )


def _waiting_deliveries() -> ColumnElement[bool]:
    return or_(
        EscalationDelivery.state.not_in(TERMINAL),
        EscalationDelivery.sms_state.in_(SMS_WAITING),
    )


async def process_deliveries(request_id: str | None = None) -> None:
    from api.src.open_phone.escalate import (
        ESCALATE_FROM_NUMBER,
        TWILIO_ACCOUNT_SID,
        TWILIO_AUTH_TOKEN,
        TWILIO_FLOW_ID,
    )

    async with AsyncSessionFactory() as session:
        query = (
            select(EscalationDelivery.id, EscalationDelivery.state)
            .where(
                _waiting_deliveries(),
                EscalationDelivery.next_attempt_at <= utcnow(),
                or_(
                    EscalationDelivery.lease_until.is_(None),
                    EscalationDelivery.lease_until <= utcnow(),
                ),
            )
            .order_by(EscalationDelivery.next_attempt_at)
            .limit(20)
        )
        if request_id:
            query = query.where(EscalationDelivery.request_id == request_id)
        due = (await session.execute(query)).all()
    async with httpx.AsyncClient(
        auth=(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN), timeout=20
    ) as client:
        studio = StudioClient(client, TWILIO_FLOW_ID, ESCALATE_FROM_NUMBER)
        await asyncio.gather(
            *(
                process_staff_sms(i) if state == "suppressed" else process_delivery(i, studio)
                for i, state in due
            )
        )


async def next_due_at() -> datetime | None:
    """When the wake-up should run next, by the rules the workers claim by.

    An assessment still waiting (``pending``, or ``assessing`` with a lease that
    may run out) and a call not yet settled (any state but the final ones) are
    each due at ``next_attempt_at``, or when a live lease ends: a row another
    worker holds is skipped until then, by ``process_request`` and
    ``process_delivery`` alike. A call's ``next_attempt_at`` is never later than
    its request's ten-minute deadline, so a call still waiting then is woken to
    be marked for a person. None when nothing is waiting.
    """
    now = utcnow()
    async with AsyncSessionFactory() as session:
        requests = (
            await session.execute(
                select(EscalationRequest.next_attempt_at, EscalationRequest.lease_until).where(
                    EscalationRequest.state.in_(["pending", "assessing"])
                )
            )
        ).all()
        deliveries = (
            await session.execute(
                select(EscalationDelivery.next_attempt_at, EscalationDelivery.lease_until).where(
                    _waiting_deliveries()
                )
            )
        ).all()
    times = [
        max(next_attempt_at, lease_until)
        if lease_until is not None and lease_until > now
        else next_attempt_at
        for next_attempt_at, lease_until in [*requests, *deliveries]
    ]
    return min(times, default=None)


@scheduled_job
async def recover_escalations() -> None:
    """The wake-up's run: every assessment and call that is due, then the next
    wake-up from the tables. Its import path is stored with the job; do not
    move or rename it."""
    async with wakeups.rearm(JOB_ID):
        await _recover_due()


async def _recover_due() -> None:
    async with AsyncSessionFactory() as session:
        ids = (
            await session.scalars(
                select(EscalationRequest.id)
                .where(
                    EscalationRequest.state.in_(["pending", "assessing"]),
                    EscalationRequest.next_attempt_at <= utcnow(),
                    or_(
                        EscalationRequest.lease_until.is_(None),
                        EscalationRequest.lease_until <= utcnow(),
                    ),
                )
                .order_by(EscalationRequest.next_attempt_at)
                .limit(10)
            )
        ).all()
    await asyncio.gather(process_deliveries(), *(process_request(i) for i in ids))


# Shown on the team's Scheduler page (api/src/schedulers/job_info.py).
RECOVERY_JOB_INFO = JobInfo(
    name="Emergency escalations: retry checks and calls",
    summary=(
        "Finishes the emergency check on texts to the team line, and the emergency phone "
        "calls or staff alerts, when the first attempt did not complete."
    ),
    description=(
        "When a text arrives on the team's shared Quo line, the webhook saves it and at "
        "once asks the escalation model whether it is an emergency. If it is, a Twilio "
        "Studio flow phones each escalation contact from the escalation caller ID."
        "\n\n"
        "This job finishes that work when the first attempt did not. Each run takes up to "
        "10 texts whose check is still waiting or was cut off, and up to 20 calls Twilio "
        "has not yet accepted. It asks the model again (at most three tries per text), "
        "starts the calls that are due and keeps a 30-minute cap per phone. For a different "
        "incident during that window, it texts the staff contact instead. It looks up "
        "calls whose outcome is uncertain in Twilio instead "
        "of placing them a second time. Anything still not done ten minutes after the text "
        "arrived, or out of tries, is left for a person and logged as an error."
        "\n\n"
        "It is not on a timer. A text or call that needs another try sets it for that "
        "try's time, at least 15 seconds away; the first attempt also sets it 15 seconds "
        "out in case the server stops mid-attempt. With nothing waiting it is idle. It "
        "also runs 30 seconds after each deploy, and the catch-up job sets it again if a "
        "wake-up is lost. Removed, the first attempt still happens when a text arrives."
    ),
)

QUEUE = wakeups.WakeQueue(
    job_id=JOB_ID,
    info=RECOVERY_JOB_INFO,
    run=recover_escalations,
    next_due_at=next_due_at,
)


def register_escalation_recovery() -> None:
    """Register the retry wake-up. Called at startup when background automation is
    on; it replaces the every-15-seconds job the queue had before."""
    wakeups.register_queue(QUEUE)
