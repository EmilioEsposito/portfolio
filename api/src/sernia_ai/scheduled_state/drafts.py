"""Unattended checks may revise their own unchanged drafts across runs."""

import asyncio

import logfire
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert

from api.src.database.database import AsyncSessionFactory
from api.src.google.common.service_account_auth import get_delegated_credentials
from api.src.google.gmail.service import get_gmail_service
from api.src.google.gmail.threading import GMAIL_SCOPES
from api.src.sernia_ai.scheduled_state.models import ScheduledDraft


def _current_version(mailbox: str, draft_id: str) -> str | None:
    credentials = get_delegated_credentials(user_email=mailbox, scopes=GMAIL_SCOPES)
    current = (
        get_gmail_service(credentials)
        .users()
        .drafts()
        .get(userId="me", id=draft_id, format="minimal")
        .execute()
    )
    if current.get("id") != draft_id:
        return None
    return current.get("message", {}).get("id")


async def claim_revision(mailbox: str, draft_id: str) -> bool:
    """Gmail keeps the draft ID but replaces message.id on every edit."""
    mailbox = mailbox.casefold()
    try:
        async with AsyncSessionFactory() as session:
            saved = await session.get(ScheduledDraft, (mailbox, draft_id))
            if saved is None:
                return False
            version = saved.message_id
        if await asyncio.to_thread(_current_version, mailbox, draft_id) != version:
            return False
        # Consume this version once. Competing checks or a lost update response
        # must fall back to review until a successful save records a new version.
        async with AsyncSessionFactory() as session, session.begin():
            claimed = await session.scalar(
                delete(ScheduledDraft)
                .where(
                    ScheduledDraft.mailbox == mailbox,
                    ScheduledDraft.draft_id == draft_id,
                    ScheduledDraft.message_id == version,
                )
                .returning(ScheduledDraft.message_id)
            )
        return claimed is not None
    except Exception:
        logfire.exception("Cannot verify Gmail draft version. Requesting review.")
        return False


async def remember_version(mailbox: str, saved: dict) -> None:
    """Use only provider receipts. Never retain draft content or model-supplied IDs."""
    draft_id = saved.get("id")
    version = (saved.get("message") or {}).get("id")
    if not draft_id or not version:
        return
    try:
        async with AsyncSessionFactory() as session, session.begin():
            await session.execute(
                insert(ScheduledDraft)
                .values(mailbox=mailbox.casefold(), draft_id=draft_id, message_id=version)
                .on_conflict_do_update(
                    index_elements=[ScheduledDraft.mailbox, ScheduledDraft.draft_id],
                    set_={"message_id": version},
                )
            )
    except Exception:
        # The draft is already saved. A retry would create a second copy.
        logfire.exception("Draft saved without a receipt. A later edit will require review.")
