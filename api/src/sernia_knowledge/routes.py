"""Verified team sessions can browse. Only our administrator can publish instructions."""

from difflib import unified_diff
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import defer

from api.src.agent_conversations.auth import (
    SerniaUser,
    _get_sernia_user,
    _sernia_email,
    _sernia_gate,
    is_team_admin,
)
from api.src.database.database import DBSession
from api.src.sernia_knowledge import service
from api.src.sernia_knowledge.models import KnowledgeDocument, KnowledgeRevision
from api.src.sernia_knowledge.service import KnowledgeError, Reader


async def _reader(response: Response, user: SerniaUser = Depends(_get_sernia_user)) -> Reader:
    response.headers["Cache-Control"] = "private, no-store"
    return Reader(email=_sernia_email(user), admin=is_team_admin(user))


Viewer = Annotated[Reader, Depends(_reader)]
router = APIRouter(tags=["sernia-knowledge"], dependencies=[Depends(_sernia_gate)])


class Browse(BaseModel):
    query: str = Field("", max_length=300)
    offset: int = Field(0, ge=0)
    include_prior: bool = False


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str
    title: str
    description: str = ""
    kind: str
    visibility: str
    content: str
    base_revision_id: str | None = None
    replaces_id: str | None = None


class Correction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str


def _summary(r: KnowledgeRevision) -> dict:
    return {
        "id": r.id,
        "slug": r.slug,
        "title": r.title,
        "description": r.description,
        "kind": r.kind,
        "visibility": r.visibility,
        "created_at": r.created_at,
        "published_at": r.published_at,
        "origin": r.origin,
        "actor": r.actor,
        "reviewed_by": r.reviewed_by,
    }


@router.post("/browse")
async def browse(body: Browse, viewer: Viewer, session: DBSession) -> dict:
    """Keep searches out of request URLs. Never reveal a restricted title or description."""
    stmt = (
        service._published(admin=viewer.admin, query=body.query)
        .options(defer(KnowledgeRevision.content))
        .order_by(KnowledgeRevision.title, KnowledgeRevision.slug)
    )
    drafts = []
    if viewer.admin:
        draft_query = (
            select(KnowledgeRevision)
            .where(
                KnowledgeRevision.published_at.is_(None),
                KnowledgeRevision.discarded_at.is_(None),
            )
            .options(defer(KnowledgeRevision.content))
            .order_by(KnowledgeRevision.created_at.desc())
        )
        drafts = [_summary(r) for r in await session.scalars(draft_query)]
    return {
        "can_edit": viewer.admin,
        "documents": [_summary(r) for r in await session.scalars(stmt)],
        "drafts": drafts,
    }


def _diff(previous: KnowledgeRevision | None, r: KnowledgeRevision) -> str:
    def lines(item: KnowledgeRevision | None) -> list[str]:
        if not item:
            return []
        return [
            f"Title: {item.title}\n",
            f"Description: {item.description!r}\n",
            f"Type: {item.kind}\n",
            f"Access: {item.visibility}\n",
            "\n",
            *item.content.splitlines(keepends=True),
        ]

    before, after = lines(previous), lines(r)
    if len(before) + len(after) > 10_000:
        return "Open the Markdown to review this large document in full."
    # Editors commonly omit a final newline. Keep the removed and added
    # lines separate and make the missing newline visible in that case.
    delta = unified_diff(before, after, fromfile="Previous", tofile="Selected")
    return "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in delta
    )


@router.get("/revisions/{revision_id}")
async def read(revision_id: str, viewer: Viewer, session: DBSession) -> dict:
    # A staff member cannot recover private content by opening an old team link,
    # inspecting a diff against a private revision, or guessing a draft ID.
    if not viewer.admin:
        r = await session.scalar(service._published().where(KnowledgeRevision.id == revision_id))
        if not r:
            raise KnowledgeError(404, "Document not found.")
        return {
            **_summary(r),
            "content": r.content,
            "current_id": r.id,
            "base_revision_id": None,
            "history": [],
            "diff": "",
        }
    r = await session.get(KnowledgeRevision, revision_id)
    if not r or r.discarded_at:
        raise KnowledgeError(404, "Revision not found.")
    current = await session.get(KnowledgeDocument, r.slug)
    previous = (
        await session.get(KnowledgeRevision, r.base_revision_id) if r.base_revision_id else None
    )
    history = await session.scalars(
        select(KnowledgeRevision)
        .where(KnowledgeRevision.slug == r.slug, KnowledgeRevision.published_at.is_not(None))
        .order_by(KnowledgeRevision.published_at.desc())
        .options(defer(KnowledgeRevision.content))
    )
    return {
        **_summary(r),
        "content": r.content,
        "current_id": current.published_revision_id,
        "base_revision_id": r.base_revision_id,
        "history": [_summary(v) for v in history],
        "diff": _diff(previous, r),
    }


@router.post("/drafts")
async def draft(body: Draft, viewer: Viewer, session: DBSession) -> dict:
    viewer.require_admin()
    if body.replaces_id:
        old = await service.review_draft(session, viewer, body.replaces_id, publish=False)
        if old.slug != body.slug or old.base_revision_id != body.base_revision_id:
            raise KnowledgeError(409, "Draft must keep its document and base version.")
    revision = await service.save_draft(session, viewer, **body.model_dump(exclude={"replaces_id"}))
    await session.commit()
    return {"id": revision.id}


@router.post("/drafts/{revision_id}/publish")
async def publish(revision_id: str, viewer: Viewer, session: DBSession) -> dict:
    revision = await service.review_draft(session, viewer, revision_id, publish=True)
    await session.commit()
    return {"id": revision.id}


@router.post("/drafts/{revision_id}/discard")
async def discard(revision_id: str, viewer: Viewer, session: DBSession) -> dict:
    await service.review_draft(session, viewer, revision_id, publish=False)
    await session.commit()
    return {"id": revision_id}


@router.post("/observations")
async def observations(body: Browse, viewer: Viewer, session: DBSession) -> dict:
    rows = await service.search_observations(
        session, query=body.query, include_prior=body.include_prior, limit=51, offset=body.offset
    )
    return {
        "items": [
            {
                "id": r.id,
                "subject": r.subject,
                "category": r.category,
                "content": r.content,
                "source_type": r.source_type,
                "source_id": r.source_id,
                "created_at": r.created_at,
                "actor": r.actor,
                "supersedes_id": r.supersedes_id,
            }
            for r in rows[:50]
        ],
        "has_more": len(rows) > 50,
    }


@router.post("/observations/{observation_id}/correct")
async def correct(
    observation_id: str, body: Correction, viewer: Viewer, session: DBSession
) -> dict:
    correction = await service.correct_observation(session, viewer, observation_id, body.content)
    await session.commit()
    return {"id": correction.id}
