"""Review the administrator's own MCP playbook proposals on the existing connector."""

import os

from clerk_backend_api.security.types import TokenPrefix
from fastapi import HTTPException, Request
from sernia_mcp.core.errors import ValidationError

from api.src.agent_conversations.auth import is_team_admin
from api.src.database.database import AsyncSessionFactory
from api.src.rental_listings.routes import MCP_CLIENT_ID_ENV
from api.src.sernia_knowledge import service
from api.src.sernia_knowledge.models import KnowledgeRevision
from api.src.utils.clerk import verify_serniacapital_oauth_user


async def _administrator(token: str, owner: str) -> str:
    """Check the upstream OAuth grant and current Clerk profile on both calls."""
    denied = "This action requires the verified team administrator."
    if not token.startswith(TokenPrefix.OAUTH_TOKEN_PREFIX.value):
        raise ValidationError(denied)
    request = Request(
        {"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode("ascii"))]}
    )
    try:
        user = await verify_serniacapital_oauth_user(
            request, client_id=os.environ.get(MCP_CLIENT_ID_ENV, "").strip(), fresh=True
        )
    except HTTPException:
        raise ValidationError(denied) from None
    if not is_team_admin(user):
        raise ValidationError(denied)
    email = next(
        address.email_address.lower()
        for address in user.email_addresses
        if address.id == user.primary_email_address_id
    )
    if owner != f"{user.id}:{email}":
        raise ValidationError(denied)
    return email


class PlaybookReview:
    """No private reads, arbitrary edits, or general publication endpoint."""

    async def preview(self, token: str, owner: str, revision_id: str) -> str:
        return await self._review(token, owner, revision_id, approved=None)

    async def publish(self, token: str, owner: str, revision_id: str, approved: str) -> str:
        return await self._review(token, owner, revision_id, approved=approved)

    async def _review(
        self, token: str, owner: str, revision_id: str, *, approved: str | None
    ) -> str:
        email = await _administrator(token, owner)
        async with AsyncSessionFactory() as db:
            draft = await db.get(
                KnowledgeRevision, revision_id, with_for_update=approved is not None
            )
            if (
                not draft
                or draft.origin != "agent"
                or draft.actor != f"mcp:{email}"
                or draft.visibility != "team"
                or draft.kind != "playbook"
                or not service.PLAYBOOK_PATH.fullmatch(draft.slug)
                or draft.published_at
                or draft.discarded_at
            ):
                raise ValidationError("No eligible pending playbook for this account.")
            current = await service.published_document(db, draft.slug)
            if (current.revision_id if current else None) != draft.base_revision_id or (
                current and current.kind != "playbook"
            ):
                raise ValidationError("The published version changed. Review the latest version.")
            review = (
                f"{'Replace' if current else 'Create'} {draft.slug}\n"
                f"Revision: {draft.id}\nBase: {draft.base_revision_id or 'new'}\n"
                f"Title: {draft.title}\nDescription: {draft.description}\n\n{draft.content}"
            )
            if approved is None:
                return review
            if review != approved:
                raise ValidationError("The playbook changed. Request a new review.")
            try:
                await service.review_draft(
                    db, service.Reader(email=f"mcp:{email}", admin=True), revision_id, publish=True
                )
            except service.KnowledgeError as error:
                raise ValidationError(error.detail) from error
            await db.commit()
            return f"Published team playbook revision {revision_id}."
