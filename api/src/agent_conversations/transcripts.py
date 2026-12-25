"""Durable Sernia transcripts and their small, team-visible discovery index.

A native transcript has its own opaque identity. It is only resolved from an
authorized AgentConversation row, never from a client-supplied store key.
Deleting and later recreating a chat (even a stable SMS ID) starts fresh.
"""

from typing import TYPE_CHECKING

from pydantic_ai import Conversation, DeferredToolRequests
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelRequestPart,
    ModelResponse,
    ModelResponsePart,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.usage import RunUsage
from pydantic_ai_harness.conversation_store import PostgresConversationStore
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.run_state import RUN_KEY

if TYPE_CHECKING:
    from api.src.agent_conversations.models import AgentConversation


def checkpoint_open(metadata: dict | None) -> bool:
    # A dead worker leaves 'running' on disk even after its lease expires.
    # Those checkpoints remain readable but never count as an approval.
    return ((metadata or {}).get(RUN_KEY) or {}).get("status") == "running"


async def transcript_store(session: AsyncSession) -> PostgresConversationStore:
    """Use the same transaction as the run, decision and billing rows.

    A new AsyncSession can have a logical transaction before asyncpg has
    begun one. Establish it before giving the harness the driver connection.
    Keep attachments with the messages so deleting a conversation also removes
    unreferenced attachments. The harness's separate media store retains them.
    """
    connection = await session.connection()
    driver = (await connection.get_raw_connection()).driver_connection
    if not driver.is_in_transaction():
        await connection.exec_driver_sql("SELECT 1")
    return PostgresConversationStore(connection=driver, table="sernia", media_store=None)


async def load_transcript(session: AsyncSession, row: AgentConversation) -> Conversation | None:
    if not row.transcript_id or checkpoint_open(row.metadata_):
        return None
    store = await transcript_store(session)
    transcript = await store.load(row.transcript_id, scope=AGENT_NAME)
    if transcript is None:
        # Never feed a lossy preview back to a model or an approval handler.
        raise RuntimeError("The stored Sernia transcript is missing")
    return transcript


async def save_transcript(
    session: AsyncSession,
    transcript_id: str,
    messages: list[ModelMessage],
    *,
    usage: RunUsage | None,
    deferred: DeferredToolRequests | None,
) -> None:
    # The caller owns the row lock and has already checked the run/decision IDs.
    # The history can have changed (SMS trim, compaction, Relay replies, edited
    # approvals). Let the store compare messages and branch at the first change.
    store = await transcript_store(session)
    previous = await store.read_record(transcript_id)
    total = previous.usage if previous else RunUsage()
    conversation = Conversation(
        conversation_id=transcript_id,
        revision=previous.revision if previous else None,
        messages=messages,
        usage=total + usage if usage else total,
        deferred_tool_requests=deferred,
    )
    await store.save(conversation, scope=AGENT_NAME)


def _visible_text(part: ModelRequestPart | ModelResponsePart) -> str:
    if isinstance(part, TextPart):
        return part.content
    if isinstance(part, UserPromptPart):
        if isinstance(part.content, str):
            return part.content
        return "\n".join(item for item in part.content if isinstance(item, str))
    return ""


def search_text(messages: list[ModelMessage]) -> str:
    """Exclude instructions, tool calls/results, attachments and reasoning."""
    return "\n".join(
        text for message in messages for part in message.parts if (text := _visible_text(part))
    ).replace("\x00", "")


def synthetic_requests(messages: list[ModelMessage]) -> DeferredToolRequests | None:
    """A non-model writer, such as Relay, can assemble a review card directly."""
    unreturned: dict[str, ToolCallPart] = {}
    for message in messages:
        if isinstance(message, ModelResponse):
            unreturned = {
                part.tool_call_id: part for part in message.parts if isinstance(part, ToolCallPart)
            }
        for part in message.parts:
            if isinstance(part, ToolReturnPart):
                unreturned.pop(part.tool_call_id, None)
    return DeferredToolRequests(approvals=list(unreturned.values())) if unreturned else None


def summary_messages(
    messages: list[ModelMessage], deferred: DeferredToolRequests | None
) -> list[ModelMessage]:
    """Only first/last visible previews and the exact approved-for-review batch."""
    first = last = first_answer = None
    for message in messages:
        for part in message.parts:
            if not (text := _visible_text(part)):
                continue
            snippet = text[:384]
            if isinstance(part, UserPromptPart):
                last = ModelRequest(parts=[UserPromptPart(snippet)])
            else:
                last = ModelResponse(parts=[TextPart(snippet)])
                first_answer = first_answer or last
            first = first or last

    result: list[ModelMessage] = []
    for preview in (first, first_answer, last):
        if preview and all(preview is not existing for existing in result):
            result.append(preview)
    if deferred and deferred.approvals:
        result.append(ModelResponse(parts=list(deferred.approvals)))
    return result
