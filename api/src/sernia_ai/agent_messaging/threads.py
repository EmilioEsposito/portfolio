"""Return a final answer to the team chat which opened the Relay thread."""

import asyncio
from uuid import UUID

import logfire
from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from api.src.agent_conversations.identity import AGENT_NAME
from api.src.agent_conversations.models import AgentConversation
from api.src.agent_conversations.push import presence
from api.src.agent_conversations.relay import RelayThread
from api.src.database.database import AsyncSessionFactory
from api.src.sernia_ai.agent_messaging.client import Client

# A fast peer may answer before the sending HTTP request returns. In that
# window, let a final delivery wait for the outgoing receipt to be committed.
# No database transaction is held over the network call.
_sending = asyncio.Lock()


async def send_question(client: Client, chat: str, **args) -> dict:
    async with _sending:
        receipt = await client.tool("send_message", final=False, **args)
        if not receipt.get("thread") or receipt.get("id") != receipt["thread"]:
            return receipt
        try:
            async with AsyncSessionFactory.begin() as db:
                await db.execute(
                    insert(RelayThread)
                    .values(
                        installation=args["installation"],
                        connection_id=UUID(args["connection_id"]),
                        thread_id=UUID(receipt["thread"]),
                        conversation_id=chat,
                    )
                    .on_conflict_do_nothing()
                )
        except (SQLAlchemyError, ValueError):
            # The external send already succeeded. Never ask the model to
            # repeat it. An unmatched reply still gets a standalone chat.
            logfire.warn("Could not link outgoing Relay question to its chat")
        return receipt


async def receive_answer(installation: str, connection: str, sender: str, message: dict) -> bool:
    thread = message.get("thread")
    if not message["final"] or not thread or thread == message["id"]:
        return False
    key = (installation, UUID(connection), UUID(thread))
    async with _sending, AsyncSessionFactory.begin() as db:
        link = await db.get(RelayThread, key, with_for_update=True)
        if link is None:
            return False
        if link.reply:
            return link.reply["id"] == message["id"]
        chat = link.conversation_id
        changed = await db.scalar(
            update(AgentConversation)
            .where(
                AgentConversation.id == chat,
                AgentConversation.agent_name == AGENT_NAME,
                AgentConversation.modality == "web_chat",
            )
            .values(updated_at=func.now())
            .returning(AgentConversation.id)
        )
        if not changed:
            return False
        link.reply = {
            "id": message["id"],
            "sender": sender,
            "text": message["text"],
            "sent": message.get("sent"),
            "board_url": message.get("board_url"),
        }
    presence.changed(chat)
    return True
