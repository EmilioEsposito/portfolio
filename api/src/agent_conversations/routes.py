"""Shared team conversation and approval API.

Both URL mounts use this router and its verified-Sernia gate. Handler selection
uses the persisted conversation metadata, never the request's claimed agent.
Reading or listing conversations does not construct the general agent.
"""

from typing import Literal

import logfire
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from pydantic_ai.ui.vercel_ai import VercelAIAdapter

from api.src.agent_conversations.auth import (
    SerniaUser,
    _display_name,
    _get_sernia_user,
    _sernia_gate,
)
from api.src.agent_conversations.errors import LLMAPIError, _llm_error_response
from api.src.agent_conversations.history import _merge_sms_if_needed
from api.src.agent_conversations.hitl import ApprovalDecision
from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import (
    extract_pending_approval_from_messages,
    get_agent_conversation,
    get_conversation_messages,
    get_conversation_with_pending,
    list_pending_conversations,
    list_user_conversations,
    remove_conversation,
)
from api.src.agent_conversations.relay import add_relay_preview, hide_answered_receipts
from api.src.agent_conversations.run_state import (
    FOLLOW_UPS_KEY,
    lock_conversation,
    public_decision,
    public_run,
    require_idle,
)
from api.src.agent_conversations.schemas import ApprovalRequest
from api.src.database.database import DBSession
from api.src.zillow_leads.identity import is_lead_conversation

router = APIRouter(tags=["sernia-ai"], dependencies=[Depends(_sernia_gate)])


@router.post("/conversation/{conversation_id}/approve")
async def approve_conversation(
    conversation_id: str,
    body: ApprovalRequest,
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
):
    """
    Approve or deny pending tool calls for a Sernia agent conversation.
    Resumes the agent with decisions and returns the result.
    """
    # Keep agent message text out of decision logs. Preserve the existing
    # diagnostics for other edits (including control characters in email).
    decisions_log = [
        {
            "tool_call_id": d.tool_call_id,
            "approved": d.approved,
            "override_args_repr": {
                k: repr(v) for k, v in (d.override_args or {}).items() if k != "text"
            }
            or None,
        }
        for d in body.decisions
    ]
    logfire.info(
        "sernia approve",
        conversation_id=conversation_id,
        decisions=decisions_log,
    )
    clerk_user_id = user.id
    user_name = _display_name(user)

    try:
        decisions = [
            ApprovalDecision(
                tool_call_id=d.tool_call_id,
                approved=d.approved,
                override_args=d.override_args,
                denial_reason=d.reason,
            )
            for d in body.decisions
        ]

        conv = await get_agent_conversation(session, conversation_id, clerk_user_id=None)
        if conv and conv.agent_name != AGENT_NAME:
            raise HTTPException(404, "Conversation not found")
        if conv:
            require_idle(conv.metadata_)
        if conv and is_lead_conversation(conv.metadata_):
            # A Zillow lead conversation is decided in code: an approved reply
            # is sent as approved, to the address stored with it. No agent is
            # resumed, so nothing a lead wrote is read by a model with tools.
            from api.src.zillow_leads.handle import apply_approval as apply_lead_approval

            return await apply_lead_approval(
                session,
                conversation_id=conversation_id,
                metadata=conv.metadata_ or {},
                decisions=decisions,
                approver=user_name,
            )
        if (
            conv
            and (conv.metadata_ or {}).get("trigger_source") == "agent_messaging"
            and (
                (conv.metadata_ or {}).get("agent_reply_pending")
                or any(d.tool_call_id.startswith("am_") for d in decisions)
            )
        ):
            from api.src.sernia_ai.agent_messaging.approval import decide

            return await decide(
                session, conversation_id, decisions, clerk_user_id, body.user_message
            )
        from api.src.sernia_ai.conversation_handler import approve_general_conversation

        return await approve_general_conversation(
            conversation_id,
            body,
            decisions=decisions,
            conv=conv,
            user=user,
            session=session,
        )
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except LLMAPIError as e:
        # LLM provider API errors (overloaded, rate limited, etc.) — log as warning,
        # surface with appropriate status code, don't leak raw error body
        status_code, user_message = _llm_error_response(e, "approve")
        logfire.warn(
            "sernia approve LLM API error",
            conversation_id=conversation_id,
            clerk_user_id=clerk_user_id,
            error_type=type(e).__name__,
            provider_status=getattr(e, "status_code", None),
        )
        raise HTTPException(status_code=status_code, detail=user_message)
    except Exception as e:
        logfire.exception(
            "sernia approve error",
            conversation_id=conversation_id,
            clerk_user_id=clerk_user_id,
            error_type=type(e).__name__,
        )
        raise HTTPException(status_code=500, detail="An internal error occurred. Please try again.")


@router.get("/conversation/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
):
    """Get conversation details including pending approval info."""
    conv = await get_conversation_with_pending(conversation_id, clerk_user_id=None, session=session)
    if not conv or conv["agent_name"] != AGENT_NAME:
        raise HTTPException(status_code=404, detail="Conversation not found")

    return {
        "conversation_id": conversation_id,
        "pending": conv["pending"],
        "agent_name": conv["agent_name"],
        "clerk_user_id": conv["clerk_user_id"],
        "created_at": conv["created_at"].isoformat() if conv["created_at"] else None,
        "updated_at": conv["updated_at"].isoformat() if conv["updated_at"] else None,
        "status": "pending_approval" if conv["pending"] else "completed",
    }


@router.get("/conversation/{conversation_id}/messages")
async def get_conversation_messages_endpoint(
    conversation_id: str,
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
):
    """Get saved progress and authoritative run status in Vercel AI SDK format."""
    conversation = await get_agent_conversation(session, conversation_id, retries=1)
    if conversation and conversation.agent_name != AGENT_NAME:
        raise HTTPException(404, "Conversation not found")
    run = public_run(conversation.metadata_ if conversation else None)
    if run and conversation:
        run["can_steer"] = bool(
            run["status"] == "running"
            and run.get("accepts_follow_ups")
            and not run.get("cancel_requested")
            and conversation.clerk_user_id == user.id
        )
        run["follow_ups"] = (conversation.metadata_ or {}).get(FOLLOW_UPS_KEY, [])
    pydantic_messages = await get_conversation_messages(
        conversation_id,
        clerk_user_id=None,
        session=session,
        retries=1,
        include_terminal=bool(run and run["status"] in {"failed", "cancelled", "interrupted"}),
    )

    # For SMS conversations, merge live Quo messages (source of truth)
    pydantic_messages = await _merge_sms_if_needed(conversation_id, pydantic_messages)

    if not pydantic_messages:
        return {"messages": [], "conversation_id": conversation_id, "run": run, "decision": None}

    vercel_messages = VercelAIAdapter.dump_messages(pydantic_messages)
    if (
        conversation
        and (conversation.metadata_ or {}).get("trigger_source") == "agent_messaging"
        and len(vercel_messages) > 1
        and vercel_messages[0].role == "user"
        and vercel_messages[1].role == "assistant"
        and any(
            getattr(part, "text", "").startswith("Incoming agent message from ")
            for part in vercel_messages[1].parts
        )
    ):
        # Keep the kickoff instructions for the model. They were generated by
        # the receiver, so they shouldn't appear as a message from a teammate.
        vercel_messages = vercel_messages[1:]
    pending = extract_pending_approval_from_messages(pydantic_messages, for_display=True)
    if run and run["status"] != "completed":
        pending = []
    # The calls of a submitted decision stay in `pending` until its run is saved.
    decision = public_decision(conversation.metadata_ if conversation else None)
    if (
        decision
        and decision["status"] == "interrupted"
        and not any(p["tool_call_id"] in decision["call_ids"] for p in pending)
    ):
        decision = None  # The stopped run did save its results: nothing is left to close.

    messages = [msg.model_dump(by_alias=True) for msg in vercel_messages]
    hide_answered_receipts(messages)
    if pending and conversation:
        add_relay_preview(
            pending, (conversation.metadata_ or {}).get("relay_targets") or {}, messages
        )
    return {
        "messages": messages,
        "conversation_id": conversation_id,
        "pending": pending,
        "run": run,
        "decision": decision,
        **_lead_links(conversation.metadata_ if conversation else None),
    }


def _lead_links(metadata: dict | None) -> dict:
    """Whether this is a Zillow lead conversation, and its hand-off links.

    A lead conversation cannot be continued in chat: a message typed there
    hands the lead to the general agent in a new conversation
    (``sernia_ai/lead_hand_off.py``). Each side names the other so the page
    can link them.
    """
    metadata = metadata or {}
    lead = is_lead_conversation(metadata)
    return {
        "lead_conversation": lead,
        # The lead's page (/team/leads/threads/<id>), which the chat links as "Open lead".
        "lead_thread_id": metadata.get("lead_thread_id") if lead else None,
        "hand_off_to": (metadata.get("hand_off") or {}).get("to") if lead else None,
        "hand_off_from": (metadata.get("hand_off_from") or {}).get("conversation_id"),
    }


@router.get("/workflow/pending")
async def list_pending_workflows(
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
):
    """List Sernia conversations with pending approvals (team-wide)."""
    pending = await list_pending_conversations(
        agent_name=AGENT_NAME,
        clerk_user_id=None,
        session=session,
    )
    return {"conversations": pending, "count": len(pending)}


@router.get("/conversations/history")
async def get_conversation_history(
    user: SerniaUser = Depends(_get_sernia_user),
    limit: int = 20,
    offset: int = 0,
    modality: str | None = None,
):
    """List recent conversations for all Sernia users (shared team context)."""
    conversations = await list_user_conversations(
        clerk_user_id=None,
        agent_name=AGENT_NAME,
        limit=limit,
        offset=offset,
        modality=modality,
    )
    return _history_response(conversations)


class ConversationSearch(BaseModel):
    query: str = Field(default="", max_length=200)
    modality: Literal["web_chat", "sms"] | None = None


@router.post("/conversations/search")
async def search_conversations(
    body: ConversationSearch,
    user: SerniaUser = Depends(_get_sernia_user),
):
    """Search current team chats. Keep personal search terms out of access URLs."""
    conversations = await list_user_conversations(
        clerk_user_id=None,
        agent_name=AGENT_NAME,
        limit=50,
        modality=body.modality,
        query_text=body.query.replace("\x00", "").strip(),
        native_only=True,
    )
    return _history_response(conversations)


def _history_response(conversations: list[dict]) -> dict:
    for conversation in conversations:
        conversation["run"] = public_run({"web_chat_run": conversation.get("run")})
    return {
        "conversations": conversations,
        "count": len(conversations),
    }


@router.delete("/conversation/{conversation_id}")
async def delete_conversation_endpoint(
    conversation_id: str,
    user: SerniaUser = Depends(_get_sernia_user),
    session: DBSession = None,
):
    """Delete a conversation (any Sernia user can delete any Sernia conversation)."""
    await lock_conversation(session, conversation_id)
    conversation = await get_agent_conversation(session, conversation_id, retries=1)
    if not conversation or conversation.agent_name != AGENT_NAME:
        raise HTTPException(status_code=404, detail="Conversation not found")
    require_idle(conversation.metadata_)
    await remove_conversation(session, conversation)
    await session.commit()
    return {"success": True, "conversation_id": conversation_id}
