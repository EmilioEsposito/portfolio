"""Private knowledge, independent of the model and its transport.

Callers own the transaction. Agent reads select current team publications only.
Drafts have immutable content and an exact parent. Only a signed-in administrator
can publish. An import may initialize a missing document, never overwrite one.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import and_, exists, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from api.src.google.gmail.models import EmailMessage
from api.src.open_phone.models import OpenPhoneEvent
from api.src.sernia_knowledge.models import (
    KnowledgeDocument as Document,
)
from api.src.sernia_knowledge.models import KnowledgeObservation as Observation
from api.src.sernia_knowledge.models import (
    KnowledgeRevision as Revision,
)
from api.src.sernia_knowledge.models import new_id

MAX_CONTENT = 512_000
PLAYBOOK_PATH = re.compile(r"\.claude/skills/([a-z0-9][a-z0-9_-]{0,63})/SKILL\.md")
_RESERVED = {
    "instrumentation",
    "zillow-auto-reply",
    "showing-bookings",
    "rental-listing-data",
    "sernia-workspace",
}


class KnowledgeError(HTTPException):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(status, message)


@dataclass(frozen=True)
class Published:
    slug: str
    title: str
    description: str
    kind: str
    content: str
    revision_id: str


def _published(*, admin: bool = False, query: str | None = None):
    stmt = (
        select(Revision)
        .join(
            Document,
            and_(Document.slug == Revision.slug, Document.published_revision_id == Revision.id),
        )
        .where(Revision.published_at.is_not(None))
    )
    if not admin:
        stmt = stmt.where(Revision.visibility == "team")
    if query and (q := query.strip()):
        stmt = stmt.where(
            or_(
                *(
                    field.icontains(q, autoescape=True)
                    for field in (
                        Revision.title,
                        Revision.description,
                        Revision.slug,
                        Revision.content,
                    )
                )
            )
        )
    return stmt


def _public(r: Revision) -> Published:
    return Published(r.slug, r.title, r.description, r.kind, r.content, r.id)


async def published_document(session: AsyncSession, slug: str) -> Published | None:
    row = await session.scalar(_published().where(Revision.slug == slug))
    return _public(row) if row else None


async def published_documents(
    session: AsyncSession, *, kind: str | None = None, query: str | None = None
) -> list[Published]:
    stmt = _published(query=query).order_by(Revision.slug)
    if kind is not None:
        stmt = stmt.where(Revision.kind == kind)
    return [_public(row) for row in await session.scalars(stmt)]


def _validate(
    slug: str, kind: str, title: str, description: str, content: str, visibility: str
) -> None:
    if (
        not slug
        or len(slug) > 300
        or "\\" in slug
        or any(
            not part or part != part.strip() or part in {".", "..", ".git"}
            for part in slug.split("/")
        )
        or not slug.lower().endswith((".md", ".txt", ".json"))
    ):
        raise KnowledgeError(422, "Use a relative .md, .txt or .json path.")
    if kind not in {"instruction", "playbook", "reference"} or visibility not in {
        "team",
        "private",
    }:
        raise KnowledgeError(422, "Invalid document type or audience.")
    skill = PLAYBOOK_PATH.fullmatch(slug)
    if kind == "playbook":
        if not skill or skill[1] in _RESERVED:
            raise KnowledgeError(
                422, "Use an available playbook path like .claude/skills/my-task/SKILL.md."
            )
    elif skill:
        raise KnowledgeError(422, "A skill path must contain a playbook.")
    if not title.strip() or len(title) > 240 or len(description) > 2048:
        raise KnowledgeError(422, "Give the document a short title and description.")
    if any(ord(c) < 32 for c in slug + title) or "\0" in content + description:
        raise KnowledgeError(422, "Invalid control characters in document.")
    if not content.strip() or len(content) > MAX_CONTENT:
        raise KnowledgeError(
            422, f"Document must contain between 1 and {MAX_CONTENT:,} characters."
        )


def _publish(doc: Document, revision: Revision, actor: str) -> None:
    revision.published_at = datetime.now(UTC)
    revision.reviewed_by = actor
    doc.published_revision_id = revision.id


async def _save(
    session: AsyncSession,
    *,
    actor: str,
    origin: str,
    slug: str,
    title: str,
    kind: str,
    content: str,
    description: str,
    base_revision_id: str | None,
    visibility: str,
    publish: bool = False,
) -> Revision:
    _validate(slug, kind, title, description, content, visibility)
    if not actor or len(actor) > 240 or "\0" in actor:
        raise KnowledgeError(422, "Invalid author.")
    created = await session.scalar(
        insert(Document).values(slug=slug).on_conflict_do_nothing().returning(Document.slug)
    )
    if not created and origin == "import":
        raise KnowledgeError(409, "Document already exists.")
    doc = await session.get(Document, slug, with_for_update=True, populate_existing=True)
    if doc is None or doc.published_revision_id != base_revision_id:
        raise KnowledgeError(
            409, "The published version changed. Open the latest version and try again."
        )
    if base_revision_id and origin == "agent":
        current = await published_document(session, slug)
        if not current or current.kind != kind:
            raise KnowledgeError(
                403, "Only edits to a published team document of the same type are allowed."
            )
    revision = Revision(
        slug=slug,
        actor=actor,
        title=title.strip(),
        kind=kind,
        content=content,
        description=description.strip(),
        base_revision_id=base_revision_id,
        visibility=visibility,
        origin=origin,
    )
    session.add(revision)
    await session.flush()
    if publish:
        _publish(doc, revision, actor)
        await session.flush()
    return revision


async def propose_document(
    session: AsyncSession,
    *,
    actor: str,
    slug: str,
    title: str,
    kind: str,
    content: str,
    description: str = "",
    base_revision_id: str | None = None,
) -> Revision:
    """The only agent document write. No choice of visibility or publication."""
    return await _save(
        session,
        actor=actor,
        origin="agent",
        slug=slug,
        title=title,
        kind=kind,
        content=content,
        description=description,
        base_revision_id=base_revision_id,
        visibility="team",
    )


async def import_document(
    session: AsyncSession,
    *,
    slug: str,
    title: str,
    kind: str,
    content: str,
    description: str = "",
    visibility: str = "team",
    actor: str = "migration",
    publish: bool = True,
) -> Revision:
    """For the one-time migration only, never exposed as a tool or route."""
    return await _save(
        session,
        actor=actor,
        origin="import",
        slug=slug,
        title=title,
        kind=kind,
        content=content,
        description=description,
        base_revision_id=None,
        visibility=visibility,
        publish=publish,
    )


@dataclass(frozen=True)
class Reader:
    """Derived exclusively from the verified team session at the HTTP boundary."""

    email: str
    admin: bool

    def require_admin(self) -> None:
        if not self.admin:
            raise KnowledgeError(403, "Administrator access required.")


async def save_draft(
    session: AsyncSession,
    reader: Reader,
    *,
    slug: str,
    title: str,
    kind: str,
    content: str,
    description: str,
    base_revision_id: str | None,
    visibility: str,
) -> Revision:
    reader.require_admin()
    return await _save(
        session,
        actor=reader.email,
        origin="editor",
        slug=slug,
        title=title,
        kind=kind,
        content=content,
        description=description,
        base_revision_id=base_revision_id,
        visibility=visibility,
    )


async def review_draft(
    session: AsyncSession, reader: Reader, revision_id: str, *, publish: bool
) -> Revision:
    """Lock the exact proposal, then the single publication pointer. First reviewer wins."""
    reader.require_admin()
    r = await session.get(Revision, revision_id, with_for_update=True, populate_existing=True)
    if r is None:
        raise KnowledgeError(404, "Draft not found.")
    if r.published_at or r.discarded_at:
        raise KnowledgeError(409, "Someone has already reviewed this draft.")
    if publish:
        doc = await session.get(Document, r.slug, with_for_update=True, populate_existing=True)
        if not doc or doc.published_revision_id != r.base_revision_id:
            raise KnowledgeError(
                409, "A newer version is live. Reapply the edit to the latest version."
            )
        _validate(r.slug, r.kind, r.title, r.description, r.content, r.visibility)
        _publish(doc, r, reader.email)
    else:
        r.discarded_at = datetime.now(UTC)
        r.reviewed_by = reader.email
    await session.flush()
    return r


# A source establishes that a message arrived. Its contents remain untrusted.
async def _source(session: AsyncSession, source_id: str) -> str:
    if re.fullmatch(r"[0-9a-f]{12,32}", source_id):
        stmt = select(EmailMessage.id).where(
            EmailMessage.message_id == source_id,
            ~EmailMessage.label_ids.any("SENT"),
            ~EmailMessage.label_ids.any("DRAFT"),
        )
        if await session.scalar(stmt.limit(1)) is not None:
            return "gmail"
    if re.fullmatch(r"AC[a-zA-Z0-9_-]{1,100}", source_id):
        obj = OpenPhoneEvent.event_data["data"]["object"]
        stmt = select(OpenPhoneEvent.id).where(
            OpenPhoneEvent.event_type.in_(["message.received", "call.completed"]),
            obj["id"].as_string() == source_id,
            obj["direction"].as_string() == "incoming",
        )
        if await session.scalar(stmt.limit(1)) is not None:
            return "quo"
    raise KnowledgeError(422, "Use the original ID of an incoming Gmail or Quo message or call.")


def _observation_content(content: str) -> str:
    if not content.strip() or len(content) > 4000 or "\0" in content:
        raise KnowledgeError(422, "Enter an observation of up to 4,000 characters.")
    return content.strip()


async def _append(
    session: AsyncSession,
    *,
    actor: str,
    subject: str,
    category: str,
    content: str,
    source_type: str,
    source_id: str,
    supersedes_id: str | None,
) -> Observation:
    content = _observation_content(content)
    subject, category = subject.strip(), category.strip()
    if (
        not subject
        or not category
        or not actor
        or len(subject) > 200
        or len(category) > 80
        or len(actor) > 240
        or any(ord(c) < 32 for c in subject + category + actor)
    ):
        raise KnowledgeError(422, "Supply a short subject and category.")
    if supersedes_id is not None:
        prior = await session.get(Observation, supersedes_id)
        if not prior or prior.subject != subject or prior.category != category:
            raise KnowledgeError(422, "Corrections must refer to the same subject and category.")
        if prior.source_type == "team" and source_type != "team":
            raise KnowledgeError(403, "A report cannot replace a team correction.")
    created = await session.scalar(
        insert(Observation)
        .values(
            actor=actor,
            subject=subject,
            category=category,
            content=content,
            source_type=source_type,
            source_id=source_id,
            supersedes_id=supersedes_id,
        )
        .on_conflict_do_nothing()
        .returning(Observation)
    )
    if created:
        return created
    prior = await session.scalar(
        select(Observation).where(
            Observation.source_type == source_type,
            Observation.source_id == source_id,
            Observation.subject == subject,
            Observation.category == category,
        )
    )
    if prior and prior.supersedes_id == supersedes_id:
        return prior
    raise KnowledgeError(409, "This report has already been recorded or corrected.")


async def record_observation(
    session: AsyncSession,
    *,
    actor: str,
    subject: str,
    category: str,
    content: str,
    source_message_id: str,
    supersedes_id: str | None = None,
) -> Observation:
    return await _append(
        session,
        actor=actor,
        subject=subject,
        category=category,
        content=content,
        source_type=await _source(session, source_message_id),
        source_id=source_message_id,
        supersedes_id=supersedes_id,
    )


async def correct_observation(
    session: AsyncSession, reader: Reader, observation_id: str, content: str
) -> Observation:
    reader.require_admin()
    previous = await session.get(Observation, observation_id)
    if not previous:
        raise KnowledgeError(404, "Observation not found.")
    return await _append(
        session,
        actor=reader.email,
        subject=previous.subject,
        category=previous.category,
        content=content,
        source_type="team",
        source_id=new_id(),
        supersedes_id=previous.id,
    )


async def search_observations(
    session: AsyncSession,
    *,
    query: str = "",
    subject: str | None = None,
    limit: int = 30,
    include_prior: bool = False,
    offset: int = 0,
) -> list[Observation]:
    stmt = select(Observation)
    if not include_prior:
        newer = aliased(Observation)
        stmt = stmt.where(~exists().where(newer.supersedes_id == Observation.id))
    if subject:
        stmt = stmt.where(Observation.subject == subject)
    if query.strip():
        stmt = stmt.where(
            or_(
                *(
                    field.icontains(query.strip(), autoescape=True)
                    for field in (
                        Observation.subject,
                        Observation.category,
                        Observation.content,
                        Observation.source_id,
                    )
                )
            )
        )
    return list(
        await session.scalars(
            stmt.order_by(Observation.created_at.desc(), Observation.id.desc())
            .offset(max(0, offset))
            .limit(max(1, min(limit, 100)))
        )
    )
