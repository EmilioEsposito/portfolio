"""
Routes for the Sernia AI agent.

All routes are gated to @serniacapital.com users via a router-level dependency.
The verified Clerk User object is stashed on request.state.sernia_user by the
gate and retrieved by individual handlers via the SerniaUser dependency.
"""

import json
from typing import Annotated
from uuid import UUID, uuid4

import logfire
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from pydantic_ai.ui.vercel_ai import VercelAIAdapter
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from starlette.responses import Response

from api.src.agent_conversations.auth import (
    SerniaUser,
    _display_name,
    _get_sernia_user,
    _sernia_email,
    _sernia_gate,
)
from api.src.agent_conversations.history import _merge_sms_if_needed
from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import (
    get_agent_conversation,
    get_conversation_messages,
    save_agent_conversation,
)
from api.src.agent_conversations.push.routes import router as push_router
from api.src.agent_conversations.run_state import (
    FOLLOW_UPS_KEY,
    RUN_KEY,
    lock_conversation,
    require_idle,
)
from api.src.database.app_settings import AppSetting
from api.src.database.database import DBSession
from api.src.sernia_ai import lead_hand_off
from api.src.sernia_ai.agent_messaging.approval import decline_for_chat, reply_context
from api.src.sernia_ai.agent_messaging.routes import team as agent_messaging_team
from api.src.sernia_ai.chat_runs import (
    ChatRun,
    cancel_run,
    new_run,
)
from api.src.sernia_ai.config import WORKSPACE_PATH
from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.general_agent import sernia_agent
from api.src.sernia_ai.model_config import (
    AVAILABLE_MODELS,
    ModelKey,
    get_active_model_key,
    get_active_thinking_effort,
)
from api.src.sernia_ai.steering import queue_follow_up
from api.src.sernia_ai.triggers.ai_sms_event_trigger import (
    _sanitize_tool_calls,
)
from api.src.utils.automation import _IS_PRODUCTION
from api.src.utils.chat_attachments import read_chat_request
from api.src.utils.openrouter_models import DEFAULT_THINKING_EFFORT, ThinkingEffort
from api.src.zillow_leads.identity import is_lead_conversation
from api.src.zillow_leads.settings import router as zillow_leads_router

router = APIRouter(
    prefix="/sernia-ai",
    tags=["sernia-ai"],
    dependencies=[Depends(_sernia_gate)],
)


# =============================================================================
# Streaming Chat
# =============================================================================


@router.post("/chat", response_class=Response, summary="Chat with Sernia AI assistant")
async def chat_sernia(
    request: Request,
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
) -> Response:
    """Accept and save a turn before starting a server-owned, disconnect-safe run."""
    body = await read_chat_request(request)
    conversation_id = body.get("id") or str(uuid4())
    request_id = body.get("request_id") or str(uuid4())
    if any(
        not isinstance(value, str) or not 1 <= len(value) <= 200
        for value in (conversation_id, request_id)
    ):
        raise HTTPException(400, "Invalid conversation or request ID")
    # Set by the chat page when this message hands on a Zillow lead conversation
    # (see ``lead_hand_off.py``). It counts only on a conversation's first turn.
    declined_draft = body.pop("decline_relay_draft", None)
    hand_off_from = body.pop("handoff_from", None)
    if hand_off_from is not None and (
        not isinstance(hand_off_from, str) or not 1 <= len(hand_off_from) <= 200
    ):
        raise HTTPException(400, "Invalid hand-off")
    messages = body.get("messages", [])
    last_message = messages[-1] if messages else None
    if not last_message or last_message.get("role") != "user":
        raise HTTPException(400, "A new user message is required")
    if not any(
        part.get("type") == "file"
        or (
            part.get("type") == "text"
            and isinstance(part.get("text"), str)
            and part["text"].strip()
        )
        for part in last_message.get("parts", [])
    ):
        raise HTTPException(400, "Enter a message or attach a file")
    try:
        run_input = VercelAIAdapter.build_run_input(
            json.dumps(
                {
                    **body,
                    "id": conversation_id,
                    "messages": [last_message],
                }
            ).encode()
        )
        adapter = VercelAIAdapter(agent=sernia_agent, run_input=run_input)
        accepted_messages = adapter.sanitize_messages(adapter.messages)
    except ValidationError, ValueError:
        raise HTTPException(422, "Invalid chat message") from None

    await lock_conversation(session, conversation_id)
    existing = await get_agent_conversation(session, conversation_id, retries=1)
    if existing:
        if existing.agent_name != AGENT_NAME:
            raise HTTPException(404, "Conversation not found")
        if is_lead_conversation(existing.metadata_):
            raise HTTPException(
                409,
                "This conversation belongs to the Zillow lead agent. Decide its card, or send "
                "a message from it in the team chat to hand the lead to Sernia AI.",
            )
        require_idle(existing.metadata_)
        if (existing.metadata_ or {}).get("web_chat_run", {}).get("id") == request_id:
            raise HTTPException(
                409, "This request was already accepted. Reopen the conversation to see its result."
            )

    handed_off = None
    if hand_off_from and not existing:
        handed_off = await lead_hand_off.lead_context(session, hand_off_from)
        if handed_off is None:
            raise HTTPException(404, "That lead conversation was not found.")

    verified_email = _sernia_email(user)
    prior = (existing.metadata_ or {}) if existing else {}
    history = await get_conversation_messages(
        conversation_id,
        session=session,
        # The Relay card has to be checked and closed explicitly below. Orphan
        # repair would otherwise synthesize a tool result and hide the card.
        include_terminal=not prior.get("agent_reply_pending"),
        retries=1,
    )
    # A private team follow-up replaces an automatic draft. Save the denial and
    # the real user turn together, before any model or tool can run.
    decline = {}
    if declined_draft is not None or prior.get("agent_reply_pending"):
        if not isinstance(declined_draft, str):
            raise HTTPException(409, "Review the pending Relay draft before continuing.")
        decline = decline_for_chat(history, prior, declined_draft, user.id)
    history = _sanitize_tool_calls(await _merge_sms_if_needed(conversation_id, history))
    run = new_run(request_id)
    await save_agent_conversation(
        session,
        conversation_id,
        AGENT_NAME,
        [*history, *accepted_messages],
        clerk_user_id=user.id,
        metadata={
            RUN_KEY: run,
            FOLLOW_UPS_KEY: [],
            **decline,
            **(lead_hand_off.started_from(handed_off) if handed_off else {}),
        },
    )
    if handed_off:
        # The new conversation exists now, so the lead's card can stop waiting.
        await lead_hand_off.close_lead(
            handed_off, to_conversation_id=conversation_id, by=_display_name(user)
        )
    logfire.info(
        "sernia chat accepted",
        conversation_id=conversation_id,
        request_id=request_id,
        clerk_user_id=user.id,
        user_name=_display_name(user),
        user_email=verified_email,
        db_msg_count=len(history),
        _tags=["trigger:user"],
    )
    deps = SerniaDeps(
        db_session=session,
        conversation_id=conversation_id,
        user_identifier=user.id,
        user_name=_display_name(user),
        user_email=verified_email,
        modality="web_chat",
        workspace_path=WORKSPACE_PATH,
        relay_request=reply_context({**prior, **decline}),
    )
    execution = ChatRun(adapter, history, deps, run)
    execution.start()
    response = adapter.streaming_response(execution.events())
    response.headers["X-Accel-Buffering"] = "no"
    response.headers["Cache-Control"] = "no-cache, no-transform"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Sernia-Steering"] = "1"
    response.headers["X-Conversation-Id"] = conversation_id
    return response


@router.get("/conversation/{conversation_id}/hand-off")
async def lead_hand_off_block(
    conversation_id: str,
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
) -> dict[str, str]:
    """What a chat that takes over a Zillow lead conversation opens with.

    Reads only. Nothing runs and no card changes until the chat page sends the
    person's message to ``/chat`` with ``handoff_from`` (see ``lead_hand_off.py``).
    """
    lead = await lead_hand_off.lead_context(session, conversation_id)
    if lead is None:
        raise HTTPException(404, "That lead conversation was not found.")
    return {
        "conversation_id": conversation_id,
        "block": lead_hand_off.block(lead, by=_display_name(user)),
    }


class CancelChatRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=200)


class FollowUpRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=200)
    input_id: UUID
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


@router.post("/conversation/{conversation_id}/follow-ups")
async def add_follow_up(
    conversation_id: str, body: FollowUpRequest, user: SerniaUser = Depends(_get_sernia_user)
):
    return await queue_follow_up(
        conversation_id, body.request_id, str(body.input_id), body.text, user.id
    )


@router.post("/conversation/{conversation_id}/cancel")
async def cancel_conversation_run(
    conversation_id: str,
    body: CancelChatRequest,
    user: SerniaUser = Depends(_get_sernia_user),
):
    return {"run": await cancel_run(conversation_id, body.request_id)}


# =============================================================================
# Admin
# =============================================================================


@router.get("/admin/settings")
async def get_admin_settings(
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
):
    """Return current app settings including schedule config.

    On non-production environments both the triggers kill switch and the
    schedule config are reported as their effective (forced-off) values,
    not the raw DB row. PR branches inherit rows from the parent DB, so
    the raw row would otherwise surface the production config here.
    """
    from api.src.sernia_ai.triggers.scheduled_triggers import get_schedule_config
    from api.src.zillow_leads.queue import (
        get_zillow_email_config,
    )

    available_models = [
        {
            "key": m.key,
            "label": m.label,
            "provider": m.provider,
            "cost_note": m.cost_note,
        }
        for m in AVAILABLE_MODELS
    ]

    # Compatibility response for older clients. Dedicated lead settings live
    # at /zillow-leads/settings; the old approval flag does not enable sends.
    zillow_email_config = await get_zillow_email_config()

    if not _IS_PRODUCTION:
        # Model selection is NOT hard-gated off on non-prod — PR envs should
        # exercise whatever model production has configured. Still read the DB
        # value (falls back to default) so the UI reflects reality.
        active_model = await get_active_model_key()
        active_effort = await get_active_thinking_effort()
        return {
            "triggers_enabled": False,
            "schedule_config": {"days_of_week": [], "hours": []},
            "model_config": {"model_key": active_model, "thinking_effort": active_effort},
            "zillow_email_config": zillow_email_config,
            "available_models": available_models,
        }

    result = await session.execute(select(AppSetting).where(AppSetting.key == "triggers_enabled"))
    row = result.scalar_one_or_none()
    schedule_config = await get_schedule_config()
    active_model = await get_active_model_key()
    active_effort = await get_active_thinking_effort()
    return {
        "triggers_enabled": row.value if row else True,
        "schedule_config": schedule_config,
        "model_config": {"model_key": active_model, "thinking_effort": active_effort},
        "zillow_email_config": zillow_email_config,
        "available_models": available_models,
    }


class _ScheduleConfigPayload(BaseModel):
    days_of_week: list[int]  # 0=Mon … 6=Sun
    hours: list[int]  # 0–23, ET


class _ModelConfigPayload(BaseModel):
    model_key: ModelKey
    thinking_effort: ThinkingEffort = DEFAULT_THINKING_EFFORT


class _ZillowEmailConfigPayload(BaseModel):
    debounce_seconds: int
    require_approval: bool


class _SettingsUpdateRequest(BaseModel):
    # `model_config` is reserved by Pydantic v2 for ConfigDict, so we store
    # the field under a different Python name and expose it as `model_config`
    # in the JSON body via alias.
    model_config = ConfigDict(populate_by_name=True)

    triggers_enabled: bool | None = None
    schedule_config: _ScheduleConfigPayload | None = None
    model_cfg: _ModelConfigPayload | None = Field(default=None, alias="model_config")
    zillow_email_config: _ZillowEmailConfigPayload | None = None


@router.patch("/admin/settings")
async def update_admin_settings(
    body: _SettingsUpdateRequest,
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
):
    """Update app settings (upsert). Re-registers the scheduled job when schedule changes."""
    if body.zillow_email_config is not None:
        raise HTTPException(
            status_code=410,
            detail="Zillow settings moved to /api/zillow-leads/settings.",
        )
    updated = {}
    if body.triggers_enabled is not None:
        stmt = (
            pg_insert(AppSetting)
            .values(
                key="triggers_enabled",
                value=body.triggers_enabled,
            )
            .on_conflict_do_update(
                index_elements=["key"],
                set_={"value": body.triggers_enabled},
            )
        )
        await session.execute(stmt)
        await session.commit()
        updated["triggers_enabled"] = body.triggers_enabled

    if body.schedule_config is not None:
        # Validate ranges. Empty lists are allowed and mean "no scheduled
        # checks" — the scheduled job is simply unregistered in that case.
        for d in body.schedule_config.days_of_week:
            if d < 0 or d > 6:
                raise HTTPException(status_code=422, detail=f"Invalid day_of_week: {d}")
        for h in body.schedule_config.hours:
            if h < 0 or h > 23:
                raise HTTPException(status_code=422, detail=f"Invalid hour: {h}")

        config_dict = body.schedule_config.model_dump()
        stmt = (
            pg_insert(AppSetting)
            .values(
                key="schedule_config",
                value=config_dict,
            )
            .on_conflict_do_update(
                index_elements=["key"],
                set_={"value": config_dict},
            )
        )
        await session.execute(stmt)
        await session.commit()
        updated["schedule_config"] = config_dict

        # Re-register the APScheduler job with the new config
        from api.src.sernia_ai.triggers.scheduled_triggers import apply_schedule_from_db

        await apply_schedule_from_db()

    if body.model_cfg is not None:
        # Pydantic's Literal validator already rejected unknown keys before
        # we got here — no need to re-check.
        config_dict = body.model_cfg.model_dump()
        stmt = (
            pg_insert(AppSetting)
            .values(
                key="model_config",
                value=config_dict,
            )
            .on_conflict_do_update(
                index_elements=["key"],
                set_={"value": config_dict},
            )
        )
        await session.execute(stmt)
        await session.commit()
        updated["model_config"] = config_dict

    return {"updated": updated}


# =============================================================================
# Sub-routers
# =============================================================================

router.include_router(agent_messaging_team)
router.include_router(push_router)
router.include_router(zillow_leads_router)
