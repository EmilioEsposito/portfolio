"""Correlate replies locally. Relay never sees or chooses a team chat ID."""

from typing import Any
from uuid import UUID

from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from sqlalchemy import JSON, ForeignKey, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from api.src.database.database import Base


class RelayThread(Base):
    """A question can receive one answer. A chat can have many questions in flight."""

    __tablename__ = "sernia_relay_threads"

    installation: Mapped[str] = mapped_column(primary_key=True)
    connection_id: Mapped[UUID] = mapped_column(primary_key=True)
    thread_id: Mapped[UUID] = mapped_column(primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("agent_conversations.id", ondelete="CASCADE"), index=True
    )
    reply: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


async def include_relay_replies(
    session: AsyncSession, conversation_id: str, messages: list[ModelMessage]
) -> None:
    """Hydrate completed sends as tool data, never as a user prompt or an approval.

    A reply can land while a turn rewrites history or an approval waits. Keep
    that write independent of the transcript and join only on the saved receipt.
    """
    receipts = {
        part.content["thread"]: part
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart)
        and part.tool_name == "agent_share"
        and isinstance(part.content, dict)
        and isinstance(part.content.get("thread"), str)
        and part.content.get("id") == part.content["thread"]
        and part.content.get("team_approved") is True
    }
    if not receipts:
        return
    answers = await session.execute(
        select(RelayThread.thread_id, RelayThread.reply).where(
            RelayThread.conversation_id == conversation_id, RelayThread.reply.is_not(None)
        )
    )
    for thread_id, reply in answers:
        if part := receipts.get(str(thread_id)):
            part.content = {**part.content, "untrusted_reply": reply}


def hide_answered_receipts(messages: list[dict]) -> None:
    """Hide only a generated, now-stale delivery status directly after its answered tool."""
    receipt = None
    visible = []
    for message in messages:
        if message["role"] != "assistant":
            receipt = None
            visible.append(message)
            continue
        kept = []
        for part in message["parts"]:
            if receipt and part["type"] == "text" and part["text"] == receipt:
                receipt = None
                continue
            kept.append(part)
            receipt = None
            if part["type"] == "tool-agent_share" and isinstance(out := part.get("output"), dict):
                if out.get("untrusted_reply"):
                    receipt = out.get("receipt")
        # The adapter can put the receipt in a separate assistant turn. Do not
        # leave an empty avatar when the reply replaces that entire turn.
        if kept or not message["parts"]:
            message["parts"] = kept
            visible.append(message)
    messages[:] = visible


_PREFIX = "Incoming agent message from "
_BOUNDARY = " · untrusted content\n\n"


def relay_note(sender: str, text: str) -> str:
    return f"{_PREFIX}{sender}{_BOUNDARY}{text}"


def relay_preview(note: str) -> tuple[str, str]:
    """Only a display label. Approval uses the saved pair and message identifiers."""
    header, separator, body = note.partition(_BOUNDARY)
    if not separator or not header.startswith(_PREFIX):
        return "Sernia Relay", "Incoming agent message"
    sender = header.removeprefix(_PREFIX).rsplit(" (", 1)[0].strip()
    label = f"Sernia Relay · {sender}" if sender else "Sernia Relay"
    return label, " ".join(body.split())[:100] or "Incoming agent message"


def add_relay_preview(pending: list[dict], targets: dict, messages: list[dict]) -> None:
    """Show saved delivery rules on pending cards without exposing the grant or changing tool args."""
    inputs = {}
    for call in pending:
        key = call["tool_call_id"]
        preview = targets.get(key, {}).get("preview")
        # Arguments that are not valid JSON arrive as their stored text, and stay so.
        if call["tool_name"] == "agent_share" and preview and isinstance(call["args"], dict):
            call["args"] = inputs[key] = {
                **call["args"],
                "relay_delivery": preview["relay_delivery"],
                "relay_review": preview["relay_review"],
                "board_id": targets[key].get("board_id"),
            }
    if inputs:
        for message in messages:
            for part in message["parts"]:
                key = part.get("toolCallId")
                if part.get("state") == "input-available" and key in inputs:
                    part["input"] = inputs[key]
