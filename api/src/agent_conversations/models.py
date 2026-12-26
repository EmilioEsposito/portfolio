import asyncio
import json
from datetime import datetime
from typing import Any
from uuid import uuid4

import logfire
from pydantic_ai import DeferredToolRequests
from pydantic_ai.agent import AgentRunResult
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.usage import RunUsage
from pydantic_core import to_jsonable_python
from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    bindparam,
    func,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.relay import include_relay_replies, relay_preview
from api.src.agent_conversations.run_state import active_decision, public_run
from api.src.agent_conversations.transcripts import (
    checkpoint_open,
    load_transcript,
    save_transcript,
    search_text,
    summary_messages,
    synthetic_requests,
    transcript_store,
)
from api.src.database.database import Base, provide_session
from api.src.utils.llm_cost_breakdown import gateway_billed_cost
from api.src.zillow_leads.identity import is_lead_conversation


class AgentConversation(Base):
    __tablename__ = "agent_conversations"
    __table_args__ = (
        # Composite index for efficient listing by user + agent with ordering
        Index("ix_agent_conv_user_agent_updated", "clerk_user_id", "agent_name", "updated_at"),
    )

    # conversation_id is used as the primary key
    id: Mapped[str] = mapped_column(String, primary_key=True, index=True)
    agent_name: Mapped[str] = mapped_column(String, index=True)
    # clerk_user_id is the Clerk user ID (e.g., "user_2abc123...") - used for ownership
    # Matches convention in User model (user/models.py)
    clerk_user_id: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    # user_email for display/debugging convenience
    user_email: Mapped[str | None] = mapped_column(String, nullable=True)
    # Full checkpoint while a run is active. Settled native conversations
    # keep only preview text and the pending batch in this lightweight index.
    messages: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    transcript_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    search_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    initiator_id: Mapped[str | None] = mapped_column(String, nullable=True)
    metadata_: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    # Sernia agent additions
    modality: Mapped[str | None] = mapped_column(
        String, index=True, nullable=True, server_default="web_chat"
    )
    contact_identifier: Mapped[str | None] = mapped_column(String, index=True, nullable=True)
    estimated_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    cost_last_run: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_total: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


async def get_agent_conversation(
    session: AsyncSession,
    conversation_id: str,
    clerk_user_id: str | None = None,
    retries: int = 3,
    retry_delay: float = 0.5,
) -> AgentConversation | None:
    """
    Retrieve an agent conversation by ID.

    When clerk_user_id is provided, filters by ownership. When None, returns
    the conversation regardless of owner (for shared-access agents like Sernia).

    Retries help handle race conditions where the conversation may not be
    persisted yet when approval is clicked quickly after streaming completes.
    """
    for attempt in range(retries):
        stmt = select(AgentConversation).where(
            AgentConversation.id == conversation_id,
        )
        if clerk_user_id is not None:
            stmt = stmt.where(AgentConversation.clerk_user_id == clerk_user_id)
        result = await session.execute(stmt)
        conversation = result.scalar_one_or_none()

        if conversation is not None:
            return conversation

        # Only retry if we didn't find it and have attempts left
        if attempt < retries - 1:
            logfire.info(
                f"Conversation {conversation_id} not found for user {clerk_user_id}, retrying ({attempt + 1}/{retries})..."
            )
            await asyncio.sleep(retry_delay)

    return None


async def get_conversation_messages(
    conversation_id: str,
    clerk_user_id: str | None = None,
    session: AsyncSession | None = None,
    retries: int = 3,
    retry_delay: float = 0.5,
    include_terminal: bool = False,
) -> list[ModelMessage]:
    """
    Retrieve conversation messages.

    When clerk_user_id is provided, filters by ownership. When None, returns
    messages regardless of owner (for shared-access agents like Sernia).
    Returns empty list if conversation doesn't exist.
    """
    async with provide_session(session) as s:
        conversation = await get_agent_conversation(
            s, conversation_id, clerk_user_id, retries=retries, retry_delay=retry_delay
        )
        if not conversation:
            return []
        messages, _ = await conversation_snapshot(
            s, conversation, include_terminal=include_terminal
        )
        return messages


async def conversation_snapshot(
    session: AsyncSession, row: AgentConversation, *, include_terminal: bool = False
) -> tuple[list[ModelMessage], DeferredToolRequests | None]:
    """Read a single full snapshot, including the model's original review metadata."""
    stored = await load_transcript(session, row)
    messages = (
        stored.messages if stored else ModelMessagesTypeAdapter.validate_python(row.messages or [])
    )
    if row.agent_name == AGENT_NAME and row.modality == "web_chat":
        await include_relay_replies(session, row.id, messages)
    return (
        _repair_orphaned_tool_calls(
            messages,
            row.id,
            # A settled model run can only offer the deferred batch the
            # harness returned. Unfinished calls alone confer no authorization.
            include_terminal=include_terminal
            or bool((row.metadata_ or {}).get("partial"))
            or (stored is not None and stored.deferred_tool_requests is None),
        ),
        stored.deferred_tool_requests if stored else None,
    )


def _repair_orphaned_tool_calls(
    messages: list[ModelMessage],
    conversation_id: str = "",
    include_terminal: bool = False,
) -> list[ModelMessage]:
    """Repair tool call/return mismatches in conversation history.

    Handles two scenarios that break model APIs:

    1. Orphaned ToolCallParts (calls without returns) — When an approval-gated
       tool call is saved to the DB but the ToolReturnPart never arrives
       (timeout, crash, client disconnect). Fixed by injecting synthetic returns.

    2. Orphaned ToolReturnParts (returns without calls) — When history is
       trimmed/corrupted or the main agent model changes (e.g., Anthropic to
       OpenAI) and old tool_call_ids reference non-existent calls.
       Fixed by removing the orphaned returns.

    Args:
        include_terminal: When True, also patches the last ModelResponse.
            Use this in chat flows where the user sends a new message instead
            of approving — the pending tool call becomes orphaned.
            When False (default), the last ModelResponse is preserved for
            the approve flow and GET endpoints.
    """
    if not messages:
        return messages

    # Step 1: Collect all tool_call_ids from ToolCallParts (the valid set)
    valid_call_ids: set[str] = set()
    for msg in messages:
        if isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, ToolCallPart):
                    valid_call_ids.add(part.tool_call_id)

    # Step 2: Remove orphaned ToolReturnParts (returns without matching calls)
    cleaned: list[ModelMessage] = []
    orphan_returns_removed = 0
    for msg in messages:
        if isinstance(msg, ModelRequest):
            new_parts = []
            for part in msg.parts:
                if isinstance(part, ToolReturnPart):
                    if part.tool_call_id not in valid_call_ids:
                        orphan_returns_removed += 1
                        continue
                new_parts.append(part)
            if new_parts:
                cleaned.append(ModelRequest(parts=new_parts))
        else:
            cleaned.append(msg)

    if orphan_returns_removed > 0:
        logfire.warn(
            "removed orphaned tool returns from conversation history",
            conversation_id=conversation_id,
            orphan_returns_removed=orphan_returns_removed,
        )

    # Step 3: Collect returned tool_call_ids (for orphan call detection)
    returned_ids: set[str] = set()
    for msg in cleaned:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, ToolReturnPart):
                    returned_ids.add(part.tool_call_id)

    # Find the index of the last ModelResponse
    last_response_idx = -1
    if not include_terminal:
        for i, msg in enumerate(cleaned):
            if isinstance(msg, ModelResponse):
                last_response_idx = i

    # Step 4: Add synthetic returns for orphaned ToolCallParts
    repaired: list[ModelMessage] = []
    orphan_calls_patched = False
    for i, msg in enumerate(cleaned):
        repaired.append(msg)
        if isinstance(msg, ModelResponse) and i != last_response_idx:
            orphans = [
                part
                for part in msg.parts
                if isinstance(part, ToolCallPart) and part.tool_call_id not in returned_ids
            ]
            if orphans:
                synthetic_parts = [
                    ToolReturnPart(
                        tool_name=tc.tool_name,
                        content="[Tool call was interrupted before a result was recorded.]",
                        outcome="failed",
                        tool_call_id=tc.tool_call_id,
                    )
                    for tc in orphans
                ]
                repaired.append(ModelRequest(parts=synthetic_parts))
                returned_ids.update(tc.tool_call_id for tc in orphans)
                orphan_calls_patched = True

    if orphan_calls_patched:
        logfire.warn(
            "repaired orphaned tool calls in conversation history",
            conversation_id=conversation_id,
        )

    return repaired


async def _get_user_email_from_clerk(user_id: str) -> str | None:
    """Look up user email from Clerk given a user ID."""
    try:
        from api.src.utils.clerk import clerk_client

        user = clerk_client.users.get(user_id=user_id)
        if user and user.email_addresses:
            # Prefer verified email
            for email in user.email_addresses:
                if email.verification and email.verification.status == "verified":
                    return email.email_address
            # Fallback to first email
            return user.email_addresses[0].email_address
    except Exception as e:
        logfire.warning(f"Failed to get email for user {user_id}: {e}")
    return None


def _calc_cost(input_tokens: int, output_tokens: int, model_ref: str) -> float | None:
    """Compute USD cost using genai-prices. Returns None on failure."""
    try:
        from genai_prices import Usage as GPUsage
        from genai_prices import calc_price

        price = calc_price(
            GPUsage(input_tokens=input_tokens, output_tokens=output_tokens), model_ref=model_ref
        )
        return float(round(price.total_price, 6)) if price else None
    except Exception:
        return None


def _reported_cost(messages: list[ModelMessage]) -> float | None:
    """Sum the cost the gateway itself reported for these responses.

    OpenRouter returns the exact billed amount per request on
    ``ModelResponse.provider_details`` when usage accounting is on: its own
    fee as ``cost`` and, on BYOK requests, the provider's charge as
    ``upstream_inference_cost`` (see ``gateway_billed_cost``). It is preferred
    over genai-prices: ``_calc_cost`` looks slugs like ``openai/gpt-6-luna``
    up without a provider and finds nothing, and even a provider-qualified
    list price misses web-plugin charges.
    """
    total = 0.0
    found = False
    for msg in messages:
        if not isinstance(msg, ModelResponse):
            continue
        cost = gateway_billed_cost(msg.provider_details)
        if cost is not None:
            total += cost
            found = True
    return round(total, 6) if found else None


def extract_run_usage(result: AgentRunResult) -> tuple[int | None, float | None]:
    """Return ``(total_tokens, cost_usd)`` for one agent run. Never raises.

    Cost prefers what the gateway billed (see ``_reported_cost``) and falls
    back to a genai-prices estimate for providers that don't report one.
    """
    try:
        usage = result.usage
        raw_total = usage.total_tokens
        total_tokens = raw_total if isinstance(raw_total, int) and raw_total else None

        cost = _reported_cost(result.new_messages())
        if (
            cost is None
            and isinstance(usage.input_tokens, int)
            and isinstance(usage.output_tokens, int)
            and usage.input_tokens
            and usage.output_tokens
        ):
            for msg in reversed(result.all_messages()):
                if isinstance(msg, ModelResponse) and msg.model_name:
                    cost = _calc_cost(usage.input_tokens, usage.output_tokens, msg.model_name)
                    break
        return total_tokens, cost
    except Exception:
        return None, None


# Flags describing how one particular save went. They are dropped from the
# metadata carried over to the next save so a recovered conversation doesn't
# stay marked as failed.
_TRANSIENT_METADATA_KEYS = frozenset({"partial", "error", "llm_error"})


async def save_agent_conversation(
    session: AsyncSession,
    conversation_id: str,
    agent_name: str,
    messages: list[ModelMessage] | list[Any],
    clerk_user_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    estimated_tokens: int | None = None,
    cost_last_run: float | None = None,
    modality: str | None = None,
    contact_identifier: str | None = None,
    expected_run_id: str | None = None,
    expected_decision_id: str | None = None,
    result: AgentRunResult | None = None,
) -> AgentConversation:
    """
    Save or update an agent conversation.
    Uses SQLAlchemy's merge for idiomatic upsert behavior.

    Args:
        clerk_user_id: Clerk user ID (e.g., "user_2abc123...") - used for ownership
        metadata: Merged onto the conversation's existing metadata (new keys
            win); ``None`` leaves it untouched. A conversation is saved by
            several code paths over its life — the trigger that created it,
            then web-chat turns and approvals that know nothing about how it
            started — and a replace here let any of them erase the trigger's
            routing data (``trigger_phone``, ``trigger_group_participants``)
            and provenance (``trigger_source``).
    """
    # Look up user email from Clerk for convenience/debugging
    # Skip for placeholder/system user IDs — not real Clerk users
    user_email = None
    if (
        clerk_user_id
        and clerk_user_id not in ("visitor",)
        and not clerk_user_id.startswith("system:")
    ):
        user_email = await _get_user_email_from_clerk(clerk_user_id)

    # Use session.merge which performs an upsert (SELECT + INSERT/UPDATE)
    # This is idiomatic SQLAlchemy ORM.
    # populate_existing: the caller's session may have loaded this row before a
    # long agent run; re-read it so we merge onto what is in the DB now.
    existing = await session.get(
        AgentConversation,
        conversation_id,
        populate_existing=True,
        with_for_update=bool(agent_name == AGENT_NAME or expected_run_id or expected_decision_id),
    )
    if existing and existing.agent_name != agent_name:
        raise ValueError("Conversation belongs to another agent")
    prior_metadata = existing.metadata_ if existing is not None else None
    if not expected_run_id and (public_run(prior_metadata) or {}).get("status") == "running":
        raise ValueError("Conversation has an active web run")
    if expected_run_id and (
        not checkpoint_open(prior_metadata)
        or (prior_metadata or {}).get("web_chat_run", {}).get("id") != expected_run_id
    ):
        raise ValueError("Conversation run was superseded, finished or deleted")
    # A background turn may have started before a reviewer claimed this batch.
    # Never let that turn overwrite an active decision, or let a late approval
    # overwrite a newer turn after its claim expired.
    active = active_decision(prior_metadata)
    if (active or expected_decision_id) and (active or {}).get(
        "decision_id"
    ) != expected_decision_id:
        raise ValueError("Conversation decision was superseded or expired")
    carried = {
        k: v
        for k, v in (prior_metadata if isinstance(prior_metadata, dict) else {}).items()
        if k not in _TRANSIENT_METADATA_KEYS
    }
    merged_metadata = {**carried, **(metadata or {})}

    # Legacy conversations continue in place, including any awaiting
    # approval. The lead agent has its own transcript and review protocol.
    transcript_id = existing.transcript_id if existing else None
    if existing is None and agent_name == AGENT_NAME and not is_lead_conversation(merged_metadata):
        transcript_id = uuid4().hex
    indexed_messages = messages
    if transcript_id and not checkpoint_open(merged_metadata):
        output = getattr(result, "output", None)
        deferred = output if isinstance(output, DeferredToolRequests) else None
        if merged_metadata.get("partial"):
            deferred = None
        elif result is None:
            deferred = synthetic_requests(messages)
        usage = getattr(result, "usage", None)
        await save_transcript(
            session,
            transcript_id,
            messages,
            usage=usage if isinstance(usage, RunUsage) else None,
            deferred=deferred,
        )
        indexed_messages = summary_messages(messages, deferred)
    try:
        messages_json = ModelMessagesTypeAdapter.dump_python(indexed_messages, mode="json")
    except Exception:
        logfire.exception("Failed to convert messages to JSON, using fallback")
        messages_json = _sanitize_json(to_jsonable_python(indexed_messages))

    # The Relay receiver's fixed kickoff is hidden in chat.
    visible = (
        messages[1:] if merged_metadata.get("trigger_source") == "agent_messaging" else messages
    )
    conversation = AgentConversation(
        id=conversation_id,
        agent_name=agent_name,
        clerk_user_id=clerk_user_id,
        user_email=user_email,
        messages=messages_json,
        transcript_id=transcript_id,
        search_text=search_text(visible) if transcript_id else None,
        initiator_id=existing.initiator_id if existing else clerk_user_id,
        metadata_=merged_metadata or None,
    )
    if modality is not None:
        conversation.modality = modality
    if contact_identifier is not None:
        conversation.contact_identifier = contact_identifier

    # Accumulate tokens, cost, and run_count from existing record
    if cost_last_run is not None or estimated_tokens is not None:
        prev_tokens = existing.estimated_tokens if existing else 0
        prev_cost = float(existing.cost_total) if existing else 0.0
        prev_count = existing.run_count if existing else 0
        if estimated_tokens is not None:
            conversation.estimated_tokens = prev_tokens + estimated_tokens
        if cost_last_run is not None:
            conversation.cost_last_run = cost_last_run
            conversation.cost_total = prev_cost + cost_last_run
        conversation.run_count = prev_count + 1

    # merge returns the persistent instance attached to the session
    conversation = await session.merge(conversation)
    await session.commit()

    return conversation


async def persist_agent_run_result(
    result: AgentRunResult,
    conversation_id: str,
    agent_name: str,
    clerk_user_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    modality: str | None = None,
    contact_identifier: str | None = None,
    expected_run_id: str | None = None,
    expected_decision_id: str | None = None,
) -> bool:
    """
    Convenience function to persist an agent run result to the database.
    Handles session creation and error logging.

    The native store appends or branches at the first differing message.
    Save the discovery and approval index in that same transaction.

    IMPORTANT: Always creates a fresh DB session. Route sessions can go stale
    during long-running agent calls (Neon idle timeout), so reusing them risks
    InterfaceError on commit.

    IMPORTANT: This function uses asyncio.shield to protect against cancellation.
    When called from a streaming on_complete callback, client disconnection can
    cancel the parent task. Shield ensures persistence completes regardless.

    Args:
        result: The agent run result to persist
        conversation_id: Unique ID for the conversation
        agent_name: Name of the agent
        clerk_user_id: Clerk user ID (e.g., "user_2abc123...") - used for ownership
        metadata: Optional metadata, merged onto what is stored
        modality, contact_identifier: Set on the row when given; left
            untouched when ``None``

    Returns:
        True only when the conversation was successfully committed. Existing
        callers may continue to ignore the return value.
    """
    logfire.info(
        f"persist_agent_run_result called: conversation_id={conversation_id}, agent_name={agent_name}"
    )
    if not conversation_id:
        logfire.warning("No conversation_id provided for persistence")
        return False

    async def _do_persist() -> bool:
        """Inner function that does the actual persistence."""
        try:
            async with provide_session() as s:
                all_messages = result.all_messages()
                logfire.debug(
                    f"Persisting {len(all_messages)} messages for conversation {conversation_id}"
                )

                total_tokens, cost = extract_run_usage(result)

                await save_agent_conversation(
                    session=s,
                    conversation_id=conversation_id,
                    agent_name=agent_name,
                    messages=all_messages,
                    result=result,
                    clerk_user_id=clerk_user_id,
                    metadata=metadata,
                    estimated_tokens=total_tokens,
                    cost_last_run=cost,
                    modality=modality,
                    contact_identifier=contact_identifier,
                    expected_run_id=expected_run_id,
                    expected_decision_id=expected_decision_id,
                )
            logfire.info(
                f"Conversation {conversation_id} saved to database for agent {agent_name} and clerk_user_id {clerk_user_id}"
            )
            return True
        except Exception as e:
            logfire.error(f"Failed to save conversation {conversation_id}: {e}")
            return False

    # Spawn as a background task and shield from cancellation
    task = asyncio.create_task(_do_persist())
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Parent was cancelled (e.g., client disconnected), but shield kept the
        # DB task alive. Wait for that same task so callers can distinguish a
        # confirmed commit from a failure before dispatching notifications.
        logfire.info(f"Persistence shielded from cancellation for {conversation_id}")
        try:
            return await task
        except asyncio.CancelledError:
            # The persistence task itself was cancelled independently.
            logfire.warn(f"Persistence task cancelled for {conversation_id}")
            return False


def _sanitize_json(obj: Any) -> Any:
    """Helper to ensure all data is JSON compliant, converting bytes to string placeholder."""
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_sanitize_json(v) for v in obj]
    elif isinstance(obj, bytes):
        # Convert bytes to string representation or base64 if needed.
        # For logs/history, we probably don't want huge binary blobs.
        return f"<bytes len={len(obj)}>"
    return obj


def _compute_participant(
    modality: str,
    user_email: str | None,
    contact_identifier: str | None,
    metadata: dict[str, Any],
) -> str:
    """Derive a single human-readable participant label from conversation context."""
    if modality == "sms":
        return metadata.get("trigger_contact_name") or contact_identifier or "Unknown"
    if modality in ("email", "zillow_email"):
        return (
            metadata.get("trigger_contact_name")
            or metadata.get("from_address")
            or contact_identifier
            or "Email"
        )
    if modality == "scheduled_check" or metadata.get("trigger_source") == "scheduled_check":
        return "Scheduled check"
    # web_chat or fallback
    if user_email:
        return user_email.split("@")[0]
    return "Unknown"


async def list_user_conversations(
    clerk_user_id: str | None,
    agent_name: str,
    limit: int = 20,
    offset: int = 0,
    pending_only: bool = False,
    modality: str | None = None,
    session: AsyncSession | None = None,
    query_text: str = "",
    native_only: bool = False,
) -> list[dict]:
    """
    List conversations for an agent, optionally filtered by user.

    Args:
        clerk_user_id: Clerk user ID to filter by, or None for all conversations
                       (used by shared-access agents like Sernia where all team
                       members can see all conversations).
        agent_name: Name of the agent
        limit: Maximum number of conversations to return
        offset: Number of conversations to skip (for pagination)
        pending_only: If True, only return conversations with pending approvals
        modality: Filter by modality (e.g. "web_chat", "sms", "email")
        session: Optional existing session

    Returns conversations sorted by updated_at desc with summary info.
    """
    from sqlalchemy import text

    async with provide_session(session) as s:
        # Use raw SQL to extract preview at DB level - avoids loading full messages JSON.
        # Preview rule: SMS conversations show the LAST message (the live, ongoing
        # thread is what's interesting). Relay starts with a fixed review instruction.
        # Read enough of the first response for the sender header and message preview.
        # Everything else (web chat, email triggers)
        # shows the FIRST message (the prompt or trigger that started the run, which
        # acts like the conversation title). Each branch falls back to other parts
        # of the messages array when parts[0] has no `content` (e.g. pure tool
        # calls), and finally to ``trigger_message_preview`` from metadata.
        user_filter = "AND clerk_user_id = :clerk_user_id" if clerk_user_id else ""
        modality_filter = "AND modality = :modality" if modality else ""
        if native_only and modality == "sms":
            modality_filter = "AND (modality = :modality OR metadata_ ->> 'trigger_source' = 'sms')"
        native_filter = "AND transcript_id IS NOT NULL" if native_only or query_text else ""
        # Settled native rows end in the explicit pending batch, when any.
        # Skip new closed chats before LIMIT, so ordinary activity doesn't
        # bury older decisions during the transition.
        pending_filter = (
            """
            AND (transcript_id IS NULL OR (
                COALESCE(metadata_ -> 'web_chat_run' ->> 'status', 'completed') = 'completed'
                AND messages -> -1 -> 'parts' -> 0 ->> 'part_kind' = 'tool-call'
            ))
            """
            if pending_only
            else ""
        )
        # Bound parameters and literal substring matching. No wildcard or tool-argument matches.
        search_filter = (
            """
            AND (strpos(lower(search_text), lower(:needle)) > 0
                OR strpos(lower(user_email), lower(:needle)) > 0
                OR strpos(lower(metadata_ ->> 'from_address'), lower(:needle)) > 0
                OR strpos(lower(replace(metadata_ ->> 'trigger_source', '_', ' ')), lower(:needle)) > 0
                OR strpos(lower(metadata_ ->> 'trigger_contact_name'), lower(:needle)) > 0
                OR strpos(lower(contact_identifier), lower(:needle)) > 0
                OR strpos(lower(modality), lower(:needle)) > 0)
        """
            if query_text
            else ""
        )
        # A result can match in a later turn. Show that passage instead of
        # making the team open each chat to discover what matched.
        search_preview = (
            """
            CASE WHEN strpos(lower(search_text), lower(:needle)) > 0
            THEN substr(search_text, greatest(strpos(lower(search_text), lower(:needle)) - 26, 1), 125)
            END
        """
            if query_text
            else "NULL"
        )
        query = text(f"""
            SELECT
                id,
                agent_name,
                clerk_user_id,
                user_email,
                metadata_,
                modality,
                estimated_tokens,
                cost_last_run,
                cost_total,
                run_count,
                contact_identifier,
                {search_preview} as match_preview,
                CASE
                    WHEN transcript_id IS NOT NULL AND metadata_ -> 'web_chat_run' ->> 'status' = 'running'
                    THEN LEFT(split_part(search_text, chr(10), 1), 100)
                    WHEN metadata_ ->> 'trigger_source' = 'agent_messaging' THEN
                        LEFT(messages -> 1 -> 'parts' -> 0 ->> 'content', 384)
                    WHEN modality = 'sms' THEN COALESCE(
                        NULLIF(LEFT(messages -> (json_array_length(messages) - 1) -> 'parts' -> 0 ->> 'content', 100), ''),
                        NULLIF(LEFT(messages -> (json_array_length(messages) - 2) -> 'parts' -> 0 ->> 'content', 100), ''),
                        metadata_ ->> 'trigger_message_preview',
                        LEFT(messages -> 0 -> 'parts' -> 0 ->> 'content', 100)
                    )
                    ELSE COALESCE(
                        NULLIF(LEFT(messages -> 0 -> 'parts' -> 0 ->> 'content', 100), ''),
                        NULLIF(LEFT(messages -> 1 -> 'parts' -> 0 ->> 'content', 100), ''),
                        metadata_ ->> 'trigger_message_preview',
                        LEFT(messages -> (json_array_length(messages) - 1) -> 'parts' -> 0 ->> 'content', 100)
                    )
                END as preview,
                created_at,
                updated_at
            FROM agent_conversations
            WHERE agent_name = :agent_name
              {user_filter}
              {modality_filter}
              {native_filter}
              {pending_filter}
              {search_filter}
            ORDER BY updated_at DESC, id
            LIMIT :limit
            OFFSET :offset
        """)

        params: dict = {"agent_name": agent_name, "limit": limit, "offset": offset}
        if clerk_user_id:
            params["clerk_user_id"] = clerk_user_id
        if modality:
            params["modality"] = modality

        if query_text:
            params["needle"] = query_text

        result = await s.execute(query, params)
        rows = result.fetchall()

        # For the pending filter: what each conversation waits on, found in the
        # database in one query rather than by loading every history here.
        pending_by_id: dict[str, list[dict]] = {}
        if pending_only:
            pending_by_id = await _pending_approvals(
                s,
                [row.id for row in rows if _run_settled(row.metadata_)],
            )

        conv_list = []
        for row in rows:
            pending = pending_by_id.get(row.id, [])
            has_pending = bool(pending)
            if pending_only and not has_pending:
                continue

            # Extract trigger metadata if present
            metadata = row.metadata_ or {}
            modality = row.modality or "web_chat"
            preview = row.preview or ""
            participant = _compute_participant(
                modality=modality,
                user_email=row.user_email,
                contact_identifier=row.contact_identifier,
                metadata=metadata,
            )
            # What names the conversation when its first message does not.
            title = None
            if is_lead_conversation(metadata):
                # A lead run's first message is its case prompt: name the lead,
                # the unit and the email it answered instead. Imported here: the
                # lead inbox reads this module's pending rule.
                from api.src.zillow_leads.inbox import run_label

                label = run_label(metadata)
                title = participant = label.title
                preview = label.email or label.title
            elif metadata.get("trigger_source") == "agent_messaging":
                participant, preview = relay_preview(preview)

            conv_list.append(
                {
                    "conversation_id": row.id,
                    "agent_name": row.agent_name,
                    "clerk_user_id": row.clerk_user_id,
                    "user_email": row.user_email,
                    "modality": modality,
                    "title": title,
                    "preview": row.match_preview or preview,
                    "estimated_tokens": row.estimated_tokens or 0,
                    "cost_last_run": row.cost_last_run,
                    "cost_total": row.cost_total or 0,
                    "run_count": row.run_count or 0,
                    "run": metadata.get("web_chat_run"),
                    "contact_identifier": row.contact_identifier,
                    "participant": participant,
                    "pending": pending,
                    "has_pending": has_pending,
                    "trigger_source": metadata.get("trigger_source"),
                    "trigger_contact_name": metadata.get("trigger_contact_name"),
                    # A Zillow lead's run: the team home links its page instead of the chat.
                    "lead_thread_id": metadata.get("lead_thread_id"),
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "updated_at": row.updated_at.isoformat() if row.updated_at else None,
                }
            )

        return conv_list


async def delete_conversation(
    conversation_id: str,
    clerk_user_id: str | None = None,
    session: AsyncSession | None = None,
) -> bool:
    """
    Delete a conversation, optionally restricted to a specific user.

    When clerk_user_id is provided, only deletes if user owns it.
    When None, deletes regardless of owner (for shared-access agents).

    Args:
        conversation_id: The conversation ID to delete
        clerk_user_id: Clerk user ID for ownership check, or None to skip
        session: Optional existing session

    Returns:
        True if deleted successfully

    Raises:
        ValueError: If conversation not found
    """
    async with provide_session(session) as s:
        row = await s.get(AgentConversation, conversation_id, with_for_update=True)
        if row is None or (clerk_user_id is not None and clerk_user_id != row.clerk_user_id):
            raise ValueError(f"Conversation not found: {conversation_id}")

        await remove_conversation(s, row)
        await s.commit()

        logfire.info(f"Deleted conversation {conversation_id} for user {clerk_user_id}")
        return True


async def remove_conversation(session: AsyncSession, conversation: AgentConversation) -> None:
    if conversation.transcript_id:
        store = await transcript_store(session)
        await store.delete(conversation.transcript_id, scope=AGENT_NAME)
    await session.delete(conversation)


# =============================================================================
# Pending Approval Utilities
# =============================================================================


_PENDING_APPROVALS = text("""
    WITH tail AS (
        -- Each history is read once: its messages from the last model response on.
        SELECT c.id, x.ord, x.msg
        FROM agent_conversations c
        CROSS JOIN LATERAL (
            SELECT m.ord, m.msg,
                   max(CASE WHEN m.msg->>'kind' = 'response' THEN m.ord END) OVER () AS last_response
            FROM json_array_elements(c.messages) WITH ORDINALITY AS m(msg, ord)
        ) x
        WHERE c.id IN :ids AND x.ord >= x.last_response
          AND (c.metadata_ ->> 'partial') IS DISTINCT FROM 'true'
    ),
    parts AS (
        SELECT t.id, t.ord, t.msg->>'kind' AS kind, p.part, p.part_ord
        FROM tail t
        CROSS JOIN LATERAL json_array_elements(
            CASE WHEN json_typeof(t.msg->'parts') = 'array' THEN t.msg->'parts' ELSE '[]'::json END
        ) WITH ORDINALITY AS p(part, part_ord)
    )
    SELECT c.id,
           c.part->>'tool_call_id' AS tool_call_id,
           c.part->>'tool_name' AS tool_name,
           c.part->>'args' AS args
    FROM parts c
    WHERE c.kind = 'response'
      AND c.part->>'part_kind' = 'tool-call'
      AND NOT EXISTS (
          SELECT 1 FROM parts r
          WHERE r.id = c.id
            AND r.kind = 'request'
            AND r.part->>'part_kind' = 'tool-return'
            AND r.part->>'tool_call_id' = c.part->>'tool_call_id'
      )
    ORDER BY c.id, c.ord, c.part_ord
""").bindparams(bindparam("ids", expanding=True))


def _run_settled(metadata: dict | None) -> bool:
    """Nothing is being carried out, so an unanswered call waits for a person.

    Not a web chat run still going, and not a decision already submitted: its
    calls stay unanswered in the history until the resumed run is saved.
    """
    run = (metadata or {}).get("web_chat_run")
    return (not run or run.get("status") == "completed") and not active_decision(metadata)


def _stored_args(raw: str | None, **record: str) -> Any:
    """A tool call's arguments as stored: an object, or a JSON string of one.

    Text that is not valid JSON comes back as it is. ``record`` names the call in
    a warning then, without the text: it can hold a private message.
    """
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError as e:
        if record:
            logfire.warn(
                "stored tool call arguments are not valid JSON",
                error_type=type(e).__name__,
                **record,
            )
        return raw


async def _pending_approvals(session: AsyncSession, ids: list[str]) -> dict[str, list[dict]]:
    """The tool calls waiting for approval in each conversation, by conversation id.

    The chat's rule (``get_conversation_with_pending``, which reads the history
    through ``_repair_orphaned_tool_calls``): a call in the conversation's last
    model response that no later request returns. An unanswered call further
    back was interrupted and is no longer waiting. Postgres reads each history
    once and sends back only the waiting calls: the 50 most recent histories run
    to tens of megabytes, which loading them here took seconds to transfer.
    """
    if not ids:
        return {}
    pending: dict[str, list[dict]] = {}
    for row in (await session.execute(_PENDING_APPROVALS, {"ids": ids})).all():
        pending.setdefault(row.id, []).append(
            {
                "tool_call_id": row.tool_call_id,
                "tool_name": row.tool_name,
                "args": _stored_args(
                    row.args,
                    conversation_id=row.id,
                    tool_call_id=row.tool_call_id,
                    tool_name=row.tool_name,
                ),
            }
        )
    return pending


async def pending_approvals(session: AsyncSession, ids: list[str]) -> dict[str, list[dict]]:
    """The cards waiting in each of ``ids``, by the same rule as the team's pending list.

    For readers outside this module that name the conversations themselves, such
    as the lead inbox (``zillow_leads/inbox.py``). Reads no history into Python.
    """
    return await _pending_approvals(session, ids)


def extract_pending_approval_from_messages(
    messages: list[ModelMessage], *, for_display: bool = False
) -> list[dict]:
    """
    Extract all pending approval info from stored messages.

    A tool call is pending if:
    1. There's a ToolCallPart in a ModelResponse
    2. There's NO corresponding ToolReturnPart in a subsequent ModelRequest

    This works because:
    - First run: [ModelRequest(user), ModelResponse(ToolCallPart)] - pending
    - After approval: [ModelRequest(user), ModelResponse(ToolCallPart), ModelRequest(ToolReturnPart), ModelResponse(text)] - not pending

    Arguments that are not valid JSON raise, so a call nobody can read is never
    claimed or carried out. ``for_display`` returns their stored text instead, as
    the pending list does; use it only to show a conversation.

    Returns a list of pending approvals (empty if none).
    """
    # Collect all tool_call_ids that have been returned (executed)
    returned_tool_ids: set[str] = set()
    for msg in messages:
        if isinstance(msg, ModelRequest):
            for part in msg.parts:
                if isinstance(part, ToolReturnPart):
                    returned_tool_ids.add(part.tool_call_id)

    # Find all tool calls that haven't been returned yet (pending approval)
    pending: list[dict] = []
    for msg in messages:
        if isinstance(msg, ModelResponse):
            for part in msg.parts:
                if isinstance(part, ToolCallPart):
                    if part.tool_call_id not in returned_tool_ids:
                        args = part.args
                        if isinstance(args, str):
                            args = _stored_args(args) if for_display else json.loads(args)
                        pending.append(
                            {
                                "tool_call_id": part.tool_call_id,
                                "tool_name": part.tool_name,
                                "args": args,
                            }
                        )
    return pending


async def get_conversation_with_pending(
    conversation_id: str,
    clerk_user_id: str | None = None,
    session: AsyncSession | None = None,
) -> dict | None:
    """
    Get a conversation and check if it has a pending approval.

    When clerk_user_id is provided, filters by ownership. When None, returns
    the conversation regardless of owner (for shared-access agents).

    Returns None if conversation doesn't exist.
    """
    async with provide_session(session) as s:
        conversation = await get_agent_conversation(s, conversation_id, clerk_user_id)
        if not conversation:
            return None

        messages = await get_conversation_messages(conversation_id, clerk_user_id, session=s)
        pending = (
            extract_pending_approval_from_messages(messages, for_display=True)
            if _run_settled(conversation.metadata_)
            else []
        )

        return {
            "conversation_id": conversation_id,
            "messages": messages,
            "pending": pending,
            "agent_name": conversation.agent_name,
            "clerk_user_id": conversation.clerk_user_id,
            "created_at": conversation.created_at,
            "updated_at": conversation.updated_at,
        }


async def list_pending_conversations(
    agent_name: str,
    clerk_user_id: str | None = None,
    limit: int = 50,
    session: AsyncSession | None = None,
) -> list[dict]:
    """
    List conversations that have pending approvals.

    When clerk_user_id is provided, filters by ownership. When None, returns
    all pending conversations (for shared-access agents).
    """
    return await list_user_conversations(
        clerk_user_id=clerk_user_id,
        agent_name=agent_name,
        limit=limit,
        pending_only=True,
        session=session,
    )
