"""Stored web-run status and admission locks, without constructing an agent."""

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import text

FOLLOW_UPS_KEY = "web_chat_follow_ups"
RUN_KEY = "web_chat_run"
WEB_APPROVAL_KEY = "web_approval_claim"


def public_run(metadata: dict | None) -> dict | None:
    run = (metadata or {}).get(RUN_KEY)
    if not isinstance(run, dict):
        return None
    run = dict(run)
    if run.get("status") == "running":
        try:
            if datetime.fromisoformat(run["expires_at"]) < datetime.now(UTC):
                run["status"] = "interrupted"
        except (KeyError, TypeError, ValueError):
            run["status"] = "interrupted"
    return run


async def lock_conversation(session, conversation_id: str) -> None:
    # A transaction lock also serializes admission for a not-yet-created row.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"),
        {"id": f"sernia-chat:{conversation_id}"},
    )


def require_idle(metadata: dict | None) -> None:
    claim = (metadata or {}).get(WEB_APPROVAL_KEY)
    if claim and datetime.fromisoformat(claim["expires_at"]) >= datetime.now(UTC):
        raise HTTPException(409, "A decision for this conversation is already in progress.")
    run = public_run(metadata)
    if run and run["status"] == "running":
        raise HTTPException(409, "This conversation is still running. Wait or cancel it first.")
