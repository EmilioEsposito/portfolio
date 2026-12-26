"""Reserve every scheduled delivery before dispatch. Only a provider receipt confirms it."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic_ai import ApprovalRequired, ModelRetry, RunContext
from pydantic_ai.capabilities import WrapToolExecuteHandler
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from api.src.database.database import AsyncSessionFactory
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.scheduled_state.models import ScheduledAttempt

ET = ZoneInfo("America/New_York")
CHANNELS = {
    "quo_send_sms": "sms",
    "google_send_email": "email",
    "schedule_sms": "sms",
    "schedule_email": "email",
}


def identity(channel: str, destination: str, purpose: str) -> str:
    """Key by business item, independent of wording, run, and request IDs."""
    parts = [channel, destination, purpose]
    # The same lead should not re-alert staff just because the team group changed.
    if "-sale-lead:" in purpose:
        parts = [channel, purpose]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def destination(to: str | list[str]) -> str:
    values = [to] if isinstance(to, str) else to
    return ",".join(sorted(set(value.strip().casefold() for value in values)))


def purposes(key: str) -> list[str]:
    """Treat a reminder covering multiple tasks as one hold on each item."""
    purpose = key.strip().casefold()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*:[^\x00-\x1f\x7f]{1,240}", purpose):
        raise ModelRetry(
            "Supply scheduled_item_key as purpose:source-id. Reuse the same key "
            "for this item across checks. Never retry a pending or uncertain action."
        )
    group, _, items = purpose.partition(":")
    if group in {"maintenance-follow-up", "maintenance-escalation"}:
        tasks = sorted({item.strip() for item in items.split(",")})
        if not all(re.fullmatch(r"[a-z0-9_-]+", task) for task in tasks):
            raise ModelRetry("Use maintenance task IDs separated by commas.")
        return [f"{group}:{task}" for task in tasks]
    return [purpose]


def _reservation(
    ctx: RunContext[SerniaDeps], channel: str, recipient: str, purpose: str, state: str
):
    """One owner per item, across overlapping checks. A denial also ends this attempt."""
    now = datetime.now(UTC)
    stmt = insert(ScheduledAttempt).values(
        identity=identity(channel, recipient, purpose),
        channel=channel,
        destination=recipient,
        purpose=purpose,
        conversation_id=ctx.deps.conversation_id,
        call_id=ctx.tool_call_id,
        state=state,
        updated_at=now,
    )
    if purpose.startswith(("maintenance-follow-up:", "maintenance-escalation:")):
        # Only a closed attempt may be reconsidered after the business interval.
        days = 3 if purpose.startswith("maintenance-escalation:") else 1
        today = now.astimezone(ET).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = today - timedelta(days=days - 1)
        stmt = stmt.on_conflict_do_update(
            index_elements=[ScheduledAttempt.identity],
            set_={
                "conversation_id": stmt.excluded.conversation_id,
                "call_id": stmt.excluded.call_id,
                "state": stmt.excluded.state,
                "updated_at": stmt.excluded.updated_at,
            },
            where=ScheduledAttempt.state.in_(("accepted", "closed"))
            & (ScheduledAttempt.updated_at < cutoff)
            & (ScheduledAttempt.conversation_id != ctx.deps.conversation_id),
        )
    else:
        stmt = stmt.on_conflict_do_nothing()
    return stmt.returning(ScheduledAttempt.identity)


async def _reserve(
    ctx: RunContext[SerniaDeps], channel: str, recipient: str, keys: list[str], *, state: str
) -> bool:
    # Deterministic order avoids a lock inversion for overlapping combined sends.
    async with AsyncSessionFactory() as session:
        for key in keys:
            if not await session.scalar(_reservation(ctx, channel, recipient, key, state)):
                await session.rollback()
                return False
        await session.commit()
        return True


HELD = "Held: this item already has an attempt. Check its original decision or receipt."


async def reserve_automatic(
    ctx: RunContext[SerniaDeps], channel: str, to: str | list[str], key: str
) -> bool:
    """Called inside the tool, after recipient validation and before any side effect.

    The wrapper already claims reviewed calls. For an automatic action, insert
    the durable uncertainty marker directly, with no intermediate approval.
    """
    if not getattr(ctx.deps, "scheduled_sweep", None) or ctx.tool_call_approved:
        return True
    return await _reserve(ctx, channel, destination(to), purposes(key), state="uncertain")


async def dispatch(
    ctx: RunContext[SerniaDeps], name: str, args: dict[str, Any], handler: WrapToolExecuteHandler
) -> Any:
    """Wrap normal review. Multiple checks that ask for one action get one card."""
    channel = CHANNELS[name]
    recipient = destination(args["to"])
    key = (args.get("scheduled_item_key") or "").strip()
    if not ctx.tool_call_approved:
        keys = purposes(key)
        try:
            return await handler(args)
        except ApprovalRequired:
            # SMS eligibility and line checks run before this can create a hold.
            if await _reserve(ctx, channel, recipient, keys, state="pending"):
                raise
            return HELD

    if key:
        keys = purposes(key)
    else:
        # The importer pairs outstanding approvals from before cutover with their
        # original task IDs. Never invent a fresh key from an edited message body.
        async with AsyncSessionFactory() as session:
            keys = list(
                await session.scalars(
                    select(ScheduledAttempt.purpose).where(
                        ScheduledAttempt.conversation_id == ctx.deps.conversation_id,
                        ScheduledAttempt.call_id == ctx.tool_call_id,
                        ScheduledAttempt.channel == channel,
                        ScheduledAttempt.destination == recipient,
                    )
                )
            )
        if not keys:
            return "Blocked: legacy approval has no delivery hold. Verify past delivery first."

    # Commit uncertainty BEFORE invoking anything with an external side effect.
    # A failure/crash after this point cannot turn into an automatic second send.
    async with AsyncSessionFactory() as session:
        claimed = await session.scalars(
            update(ScheduledAttempt)
            .where(
                ScheduledAttempt.identity.in_([identity(channel, recipient, key) for key in keys]),
                ScheduledAttempt.destination == recipient,
                ScheduledAttempt.conversation_id == ctx.deps.conversation_id,
                ScheduledAttempt.call_id == ctx.tool_call_id,
                ScheduledAttempt.state == "pending",
            )
            .values(state="uncertain", updated_at=datetime.now(UTC))
            .returning(ScheduledAttempt.identity)
        )
        if len(claimed.all()) != len(keys):
            await session.rollback()
            return "Blocked: the original send is no longer pending. Verify its delivery."
        await session.commit()
    return await handler(args)


async def transition(owner: tuple[str, str], previous: str, state: str) -> bool:
    """Claim or acknowledge an original attempt, including after a worker restart."""
    conversation_id, call_id = owner
    async with AsyncSessionFactory() as session, session.begin():
        changed = await session.scalar(
            update(ScheduledAttempt)
            .where(
                ScheduledAttempt.conversation_id == conversation_id,
                ScheduledAttempt.call_id == call_id,
                ScheduledAttempt.state == previous,
            )
            .values(state=state, updated_at=datetime.now(UTC))
            .returning(ScheduledAttempt.identity)
        )
    return changed is not None


async def receipt(ctx: RunContext[SerniaDeps]) -> None:
    """Called by provider wrappers after success. Free-form tool output is never proof."""
    if getattr(ctx.deps, "scheduled_sweep", None):
        await transition((ctx.deps.conversation_id, ctx.tool_call_id), "uncertain", "accepted")


async def queue_hold(ctx: RunContext[SerniaDeps]) -> dict:
    """Persist ownership before making a delayed job available to any worker."""
    if not getattr(ctx.deps, "scheduled_sweep", None):
        return {}
    owner = (ctx.deps.conversation_id, ctx.tool_call_id)
    if not await transition(owner, "uncertain", "queued"):
        raise RuntimeError("Cannot schedule a message without a delivery reservation.")
    return {"scheduled_attempt": owner}
