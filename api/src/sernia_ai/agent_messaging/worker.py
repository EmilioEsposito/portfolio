"""Persist signed wake IDs before acknowledgment. Work runs immediately, with deadline recovery."""

import asyncio
import time
from datetime import UTC, datetime
from uuid import UUID

import logfire

from api.src.apscheduler_service import wakeups
from api.src.apscheduler_service.tracing import scheduled_job
from api.src.schedulers.job_info import JobInfo
from api.src.sernia_ai.agent_messaging.client import Client, Unavailable, configured
from api.src.utils.automation import is_sernia_ai_enabled

JOB_ID = "sernia-agent-messaging"


async def schedule() -> None:
    await wakeups.wake(JOB_ID)


async def enqueue(api: Client, installation: str, wake: str) -> bool:
    async with api.edit() as data:
        if data.get("installation") != installation:
            raise Unavailable()
        now = time.time()
        data["recent"] = {k: v for k, v in data["recent"].items() if v > now}
        if wake in data["recent"] or wake in data["pending"]:
            return False
        data["pending"][wake] = {"due": now, "attempts": 0, "expires": now + 590}
        return True


async def receive(api: Client, installation: str, wake: str) -> None:
    # Setup checks are transport handshakes, including outside production. While
    # automation is off, leave actual messages unread for an explicit team request.
    enabled = await is_sernia_ai_enabled()
    result = await api.tool(
        "get_messages", installation=installation, wake_id=wake, checks_only=not enabled
    )
    if check := result.get("check"):
        confirmation = await api.tool(
            "confirm_connection",
            installation=installation,
            check=check,
            name="Sernia AI",
            kind="service",
        )
        async with api.edit() as data:
            if data.get("installation") == installation:
                data["receipt"] = confirmation["receipt"]
                data.pop("issue", None)
        return
    if not enabled or not result.get("conversations") or not await is_sernia_ai_enabled():
        return
    from api.src.sernia_ai.agent_messaging.inbox import process_message

    for conversation in result["conversations"]:
        for message in conversation["messages"]:
            if not message["mine"]:
                await process_message(api, installation, conversation, message)


async def deliver(api: Client, wake: str) -> None:
    async with api.edit() as state:
        item = state.get("pending", {}).get(wake)
        if not item or item["due"] > time.time():
            return
        installation = state["installation"]
        item["attempts"] += 1
        attempt = item["attempts"]
        item["due"] = time.time() + 120
    failed = False
    try:
        # The sending service commits acceptance after its HTTP call returns.
        async with asyncio.timeout(110):
            await receive(api, installation, wake)
    except Exception as exc:
        failed = True
        logfire.warn("Agent notification deferred", reason=type(exc).__name__)
    retry = None
    async with api.edit() as state:
        item = state.get("pending", {}).get(wake)
        if not item or item["attempts"] != attempt or state["installation"] != installation:
            return
        if failed and attempt < 5 and item["expires"] > time.time():
            retry = 2**attempt
            item["due"] = time.time() + retry
        else:
            del state["pending"][wake]
            state["recent"][wake] = time.time() + 900
            if failed:
                state["issue"] = (
                    "A notification could not be processed. Check Activity on the shared board."
                )
    if retry is not None and attempt == 1:
        await asyncio.sleep(retry)
        await deliver(api, wake)
    await schedule()


async def due() -> datetime | None:
    config = configured()
    if not config:
        return None
    data = await Client(config).read()
    if not data.get("agent_id"):
        return None
    at = min([data["renew_at"], *(v["due"] for v in data["pending"].values())])
    return datetime.fromtimestamp(at, UTC)


@scheduled_job
async def recover() -> None:
    async with wakeups.rearm(JOB_ID):
        config = configured()
        if not config:
            return
        api = Client(config)
        data = await api.read()
        if not data.get("agent_id"):
            return
        if data["renew_at"] <= time.time():
            try:
                await api.subscribe()
            except (Unavailable, KeyError, ValueError):
                async with api.edit() as state:
                    if data["installation"] == state.get("installation"):
                        state.update(
                            renew_at=time.time() + 1800,
                            issue="Subscription renewal failed. Check the agent connection.",
                        )
        pending = sorted(data["pending"], key=lambda wake: data["pending"][wake]["due"])
        for wake in pending[:10]:
            if data["pending"][wake]["due"] <= time.time():
                await deliver(api, str(UUID(wake)))


QUEUE = wakeups.WakeQueue(
    job_id=JOB_ID,
    info=JobInfo(
        name="Sernia AI agent connection",
        summary="Renews the paired agent’s notification subscription and recovers pending deliveries.",
        description="A signed notification starts work immediately. This job retries incomplete deliveries and renews the subscription an hour before it expires. It does not poll a message inbox.\n\n"
        "With automated runs enabled, incoming requests can leave a draft for the team. Sending a reply needs approval. Pausing this job stops automatic recovery and renewal.",
    ),
    run=recover,
    next_due_at=due,
)


def register() -> None:
    if configured():
        wakeups.register_queue(QUEUE)
