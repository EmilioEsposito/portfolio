"""Stored web-run status and admission locks, without constructing an agent."""

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import text

FOLLOW_UPS_KEY = "web_chat_follow_ups"
RUN_KEY = "web_chat_run"
WEB_APPROVAL_KEY = "web_approval_claim"
SMS_APPROVAL_KEY = "sms_approval"


def claim_expired(state: dict) -> bool:
    return bool(
        state.get("expires_at") and datetime.fromisoformat(state["expires_at"]) < datetime.now(UTC)
    )


def active_decision(metadata: dict | None) -> dict | None:
    for key in (WEB_APPROVAL_KEY, SMS_APPROVAL_KEY):
        claim = (metadata or {}).get(key) or {}
        if claim.get("claimed") and not claim_expired(claim):
            return claim
    return None


def public_decision(metadata: dict | None) -> dict | None:
    """The submitted decision the page has to know about, or None.

    ``running`` while the approved work is carried out, which can take minutes
    and outlives the request that submitted it. ``interrupted`` when that work
    stopped without saving its result: it may have run, so it is only closed.
    """
    claims = [(metadata or {}).get(key) or {} for key in (WEB_APPROVAL_KEY, SMS_APPROVAL_KEY)]
    claim = active_decision(metadata) or next((c for c in claims if c.get("claimed")), None)
    if claim is None:
        return None
    return {
        "status": "interrupted" if claim_expired(claim) else "running",
        "call_ids": claim.get("call_ids") or [],
        "denied_ids": claim.get("denied_ids") or [],
        "started_at": claim.get("started_at"),
    }


def public_run(metadata: dict | None) -> dict | None:
    run = (metadata or {}).get(RUN_KEY)
    if not isinstance(run, dict):
        return None
    run = dict(run)
    if run.get("status") == "running":
        try:
            if datetime.fromisoformat(run["expires_at"]) < datetime.now(UTC):
                run["status"] = "interrupted"
        except KeyError, TypeError, ValueError:
            run["status"] = "interrupted"
    return run


async def lock_conversation(session, conversation_id: str) -> None:
    # A transaction lock also serializes admission for a not-yet-created row.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:id, 0))"),
        {"id": f"sernia-chat:{conversation_id}"},
    )


def require_idle(metadata: dict | None) -> None:
    if active_decision(metadata):
        raise HTTPException(409, "A decision for this conversation is already in progress.")
    run = public_run(metadata)
    if run and run["status"] == "running":
        raise HTTPException(409, "This conversation is still running. Wait or cancel it first.")
