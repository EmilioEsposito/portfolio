"""Exercise published reads, editor review and provenance without a model or live providers."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.src.agent_conversations import auth
from api.src.database.database import engine, get_session
from api.src.google.common.config import GOOGLE_DELEGATION_EMAIL
from api.src.google.gmail.models import EmailMessage
from api.src.open_phone.models import OpenPhoneEvent
from api.src.sernia_knowledge import service as k
from api.src.sernia_knowledge.routes import router

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def db():
    async with engine.connect() as conn:
        transaction = await conn.begin()
        try:
            async with AsyncSession(
                bind=conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
            ) as session:
                yield session
        finally:
            await transaction.rollback()


def account(mailbox: str, primary: bool = True):
    return SimpleNamespace(
        id="test-user",
        primary_email_address_id="a" if primary else "other",
        email_addresses=[
            SimpleNamespace(
                id="a", email_address=mailbox, verification=SimpleNamespace(status="verified")
            )
        ],
    )


@pytest_asyncio.fixture
async def client(db, monkeypatch):
    app = FastAPI()
    app.include_router(router)

    async def sessions():
        async with AsyncSession(
            bind=db.bind, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as s:
            yield s

    async def verify(request):
        who = request.headers.get("identity")
        if not who:
            from fastapi import HTTPException

            raise HTTPException(401)
        if who == "staff":
            return account("staff@serniacapital.com")
        return account(GOOGLE_DELEGATION_EMAIL, primary=who == "admin")

    app.dependency_overrides[get_session] = sessions
    monkeypatch.setattr(auth, "verify_serniacapital_user", verify)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test.local") as c:
        yield c


def draft(**overrides):
    return {
        "slug": f"areas/{uuid4().hex} notes.md",
        "title": "Service checklist",
        "description": "When to review open requests",
        "kind": "reference",
        "content": "# Checklist\nReview open requests daily.",
        "visibility": "team",
        **overrides,
    }


async def test_protected_publish_history_cas_restore(client, db):
    original = draft()
    assert (await client.post("/browse", json={})).status_code == 401
    for role in ["staff", "secondary"]:
        assert (
            await client.post("/drafts", json=original, headers={"identity": role})
        ).status_code == 403
    client.headers["identity"] = "admin"
    assert (await client.post("/drafts", json={**original, "actor": "forged"})).status_code == 422
    saved = (await client.post("/drafts", json=original)).json()["id"]
    assert await k.published_document(db, original["slug"]) is None
    assert (
        await client.post(f"/drafts/{saved}/publish", headers={"identity": "staff"})
    ).status_code == 403
    assert (await client.post(f"/drafts/{saved}/publish")).status_code == 200
    assert (await client.post(f"/drafts/{saved}/publish")).status_code == 409
    current = await k.published_document(db, original["slug"])
    assert current.revision_id == saved
    edits = {**original, "content": "Review all open requests.", "base_revision_id": saved}
    a = (await client.post("/drafts", json=edits)).json()["id"]
    b = (await client.post("/drafts", json={**edits, "content": "Other proposal."})).json()["id"]
    preview = (await client.get(f"/revisions/{a}")).json()
    assert "-Review open requests daily." in preview["diff"].splitlines()
    assert "+Review all open requests." in preview["diff"].splitlines()
    assert (await client.post(f"/drafts/{a}/publish")).status_code == 200
    assert (await client.post(f"/drafts/{b}/publish")).status_code == 409
    assert (await client.post(f"/drafts/{b}/discard")).status_code == 200
    assert (await client.get(f"/revisions/{b}")).status_code == 404
    history = (await client.get(f"/revisions/{saved}")).json()
    assert {v["id"] for v in history["history"]} == {saved, a}
    restored = (await client.post("/drafts", json={**original, "base_revision_id": a})).json()["id"]
    assert (await client.post(f"/drafts/{restored}/publish")).status_code == 200
    assert (await k.published_document(db, original["slug"])).content == original["content"]
    assert restored != saved


async def test_no_private_or_draft_leakage_even_from_history(client, db):
    client.headers["identity"] = "admin"
    private = draft(visibility="private", content="Distinctive confidential token")
    hidden = (await client.post("/drafts", json=private)).json()["id"]
    assert (await client.post(f"/drafts/{hidden}/publish")).status_code == 200
    assert await k.published_document(db, private["slug"]) is None
    assert await k.published_documents(db, query=private["content"]) == []
    assert (
        private["slug"] in (await client.post("/browse", json={"query": private["content"]})).text
    )
    with pytest.raises(k.KnowledgeError):
        await k.propose_document(
            db,
            actor="agent",
            slug=private["slug"],
            title="new",
            kind="reference",
            content="edit",
            base_revision_id=hidden,
        )
    # Test sessions use the same connection, so close the agent's savepoint before more requests.
    await db.rollback()
    public = {
        **private,
        "base_revision_id": hidden,
        "content": "Team note only",
        "visibility": "team",
    }
    new = (await client.post("/drafts", json=public)).json()["id"]
    staff = {"identity": "staff"}
    for key in [hidden, new]:
        assert (await client.get(f"/revisions/{key}", headers=staff)).status_code == 404
    assert private["slug"] not in (await client.post("/browse", json={}, headers=staff)).text
    assert (await client.post(f"/drafts/{new}/publish")).status_code == 200
    detail = await client.get(f"/revisions/{new}", headers=staff)
    assert "no-store" in detail.headers["Cache-Control"]
    assert public["content"] in detail.text and private["content"] not in detail.text
    assert detail.json()["history"] == [] and detail.json()["diff"] == ""
    assert (await client.get(f"/revisions/{hidden}", headers=staff)).status_code == 404


async def test_agent_can_propose_never_publish_or_edit_hidden_versions(db):
    slug = f".claude/skills/test-{uuid4().hex}/SKILL.md"
    item = draft(slug=slug, kind="playbook")
    imported = await k.import_document(db, **item)
    with pytest.raises(k.KnowledgeError, match="409"):
        await k.import_document(db, **item)
    with pytest.raises(k.KnowledgeError):
        await k.propose_document(
            db, actor="bot", slug=slug, title="Change", kind="playbook", content="New"
        )
    staged = await k.propose_document(
        db,
        actor="bot",
        slug=slug,
        title="Change",
        kind="playbook",
        content="New",
        base_revision_id=imported.id,
    )
    assert staged.published_at is None and staged.origin == "agent"
    assert (await k.published_document(db, slug)).content == item["content"]
    assert (await k.published_documents(db, kind="playbook", query=slug))[
        0
    ].revision_id == imported.id
    with pytest.raises(k.KnowledgeError, match="403"):
        await k.review_draft(db, k.Reader("team", False), staged.id, publish=True)
    for invalid in (
        "../private.md",
        "/root.md",
        ".git/config.md",
        "bad\\name.md",
        "bad\nname.md",
        "file.exe",
    ):
        with pytest.raises(k.KnowledgeError, match="422"):
            await k.import_document(db, **draft(slug=invalid))
    with pytest.raises(k.KnowledgeError, match="422"):
        await k.import_document(
            db, **draft(slug=".claude/skills/zillow-auto-reply/SKILL.md", kind="playbook")
        )


def message(labels):
    return EmailMessage(
        message_id=uuid4().hex[:16],
        thread_id=uuid4().hex,
        raw_payload={},
        received_date=datetime.now(UTC),
        from_address="fixture@example.test",
        label_ids=labels,
    )


def event(direction):
    activity_id = "AC" + uuid4().hex
    return OpenPhoneEvent(
        event_id=uuid4().hex,
        event_type="message.received",
        event_data={"data": {"object": {"id": activity_id, "direction": direction}}},
    ), activity_id


async def test_verified_source_is_evidence_and_never_a_policy(db, client):
    item, sent, draft_msg = message(["INBOX"]), message(["SENT"]), message(["DRAFT"])
    event1, incoming = event("incoming")
    event2, outgoing = event("outgoing")
    db.add_all([item, sent, draft_msg, event1, event2])
    await db.commit()
    subject = uuid4().hex
    values = {
        "actor": "scheduled",
        "subject": subject,
        "category": "notice",
        "content": "Reported for April.",
    }
    for invalid in (uuid4().hex[:16], sent.message_id, draft_msg.message_id, outgoing, "arbitrary"):
        with pytest.raises(k.KnowledgeError, match="422"):
            await k.record_observation(db, **values, source_message_id=invalid)
    first = await k.record_observation(db, **values, source_message_id=item.message_id)
    assert first.source_type == "gmail"
    repeated = await k.record_observation(db, **values, source_message_id=item.message_id)
    assert repeated.id == first.id
    with pytest.raises(k.KnowledgeError, match="422"):
        await k.record_observation(
            db,
            **{**values, "subject": "different"},
            source_message_id=incoming,
            supersedes_id=first.id,
        )
    newer = await k.record_observation(
        db,
        **{**values, "content": "Reported for May."},
        source_message_id=incoming,
        supersedes_id=first.id,
    )
    assert newer.source_type == "quo"
    assert [row.id for row in await k.search_observations(db, subject=subject)] == [newer.id]
    assert len(await k.search_observations(db, query=subject, include_prior=True)) == 2
    assert await k.published_documents(db, query=subject) == []
    await db.commit()
    correction = {"content": "Corrected by the team."}
    target = f"/observations/{newer.id}/correct"
    assert (
        await client.post(target, json=correction, headers={"identity": "staff"})
    ).status_code == 403
    assert (
        await client.post(target, json=correction, headers={"identity": "admin"})
    ).status_code == 200
    assert (
        await client.post(target, json=correction, headers={"identity": "admin"})
    ).status_code == 409
    observed = (
        await client.post("/observations", json={"query": subject}, headers={"identity": "staff"})
    ).json()["items"]
    assert len(observed) == 1 and observed[0]["source_type"] == "team"
    with pytest.raises(k.KnowledgeError, match="403"):
        await k.record_observation(
            db, **values, source_message_id=incoming, supersedes_id=observed[0]["id"]
        )
