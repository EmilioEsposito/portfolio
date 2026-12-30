"""Publication requires both the existing administrator and an eligible MCP draft."""

from uuid import uuid4

import pytest
from sernia_mcp.core.errors import ValidationError

from api.src.google.common.config import GOOGLE_DELEGATION_EMAIL
from api.src.sernia_ai.tools.local_mcp import ALLOWED
from api.src.sernia_knowledge import service
from api.src.sernia_mcp_host import playbook_review
from api.src.sernia_mcp_host.knowledge import TeamKnowledge
from api.src.tests import test_knowledge_runtime, test_showing_mcp_routes
from api.src.tests.test_sernia_knowledge import account

clerk = test_showing_mcp_routes.clerk
knowledge_sessions = test_knowledge_runtime.knowledge_sessions
pytestmark = pytest.mark.asyncio

TOKEN = "oat_fixture"
OWNER = f"user_test:{GOOGLE_DELEGATION_EMAIL}"


@pytest.fixture
def review(clerk, knowledge_sessions, monkeypatch):
    admin = account(GOOGLE_DELEGATION_EMAIL)
    admin.id = "user_test"
    clerk.users.get_async.return_value = admin
    monkeypatch.setattr(playbook_review, "AsyncSessionFactory", knowledge_sessions)
    return playbook_review.PlaybookReview()


async def new_draft():
    uri = f"skill://sample-{uuid4().hex}/SKILL.md"
    link = await TeamKnowledge().propose(
        uri, "# Inspect records\n\nStep one", actor=GOOGLE_DELEGATION_EMAIL
    )
    return uri, link.split("?revision=")[1]


async def test_admin_preview_does_not_publish_and_confirm_matches_exact_revision(review):
    assert {"publish_playbook", "_confirm_publish_playbook", "write_resource"}.isdisjoint(ALLOWED)
    uri, rid = await new_draft()
    api = TeamKnowledge()
    preview = await review.preview(TOKEN, OWNER, rid)
    assert "Step one" in preview and rid in preview and uri not in await api.context()
    with pytest.raises(ValidationError, match="changed"):
        await review.publish(TOKEN, OWNER, rid, preview + "changed")
    assert uri not in await api.context()
    assert rid in await review.publish(TOKEN, OWNER, rid, preview)
    assert await api.read(uri) == "# Inspect records\n\nStep one"
    with pytest.raises(ValidationError, match="No eligible"):
        await review.publish(TOKEN, OWNER, rid, preview)


@pytest.mark.parametrize(
    "reason", ["staff", "secondary", "unverified", "client", "session", "subject"]
)
async def test_admin_rechecked_even_with_a_cached_profile(review, clerk, reason):
    uri, rid = await new_draft()
    preview = await review.preview(TOKEN, OWNER, rid)
    user = clerk.users.get_async.return_value
    token, owner = TOKEN, OWNER
    if reason == "staff":
        user = account("somebody@serniacapital.com")
        user.id = "user_test"
        clerk.users.get_async.return_value = user
        owner = "user_test:somebody@serniacapital.com"
    elif reason == "secondary":
        clerk.users.get_async.return_value = account(GOOGLE_DELEGATION_EMAIL, primary=False)
        clerk.users.get_async.return_value.id = "user_test"
    elif reason == "unverified":
        user.email_addresses[0].verification.status = "unverified"
    elif reason == "client":
        clerk.oauth.payload["client_id"] = "another"
    elif reason == "session":
        token = "session"
    else:
        owner = f"user_other:{GOOGLE_DELEGATION_EMAIL}"
    with pytest.raises(ValidationError, match="administrator"):
        await review.publish(token, owner, rid, preview)
    with pytest.raises(ValidationError, match="administrator"):
        await review.preview(token, owner, rid)
    assert uri not in await TeamKnowledge().context()


@pytest.mark.parametrize(
    "kind", ["private", "editor", "staff", "agent", "reference", "instruction"]
)
async def test_unavailable_drafts_show_no_content(review, knowledge_sessions, kind):
    slug = f".claude/skills/sample-{uuid4().hex}/SKILL.md"
    doc = dict(slug=slug, kind="playbook", title="Sample", content="Restricted material")
    async with knowledge_sessions.begin() as db:
        if kind in {"editor", "private"}:
            draft = await service.save_draft(
                db,
                service.Reader(GOOGLE_DELEGATION_EMAIL, True),
                **doc,
                visibility="private" if kind == "private" else "team",
                description="",
                base_revision_id=None,
            )
        else:
            actor = "mcp:" + GOOGLE_DELEGATION_EMAIL
            if kind in {"reference", "instruction"}:
                doc.update(slug=uuid4().hex + ".md", kind=kind)
            elif kind == "staff":
                actor = "mcp:another@example.com"
            else:
                actor = "chat:" + GOOGLE_DELEGATION_EMAIL
            draft = await service.propose_document(db, **doc, actor=actor, base_revision_id=None)
    with pytest.raises(ValidationError, match="No eligible"):
        await review.preview(TOKEN, OWNER, draft.id)
    with pytest.raises(ValidationError, match="No eligible"):
        await review.publish(TOKEN, OWNER, draft.id, draft.content)


async def test_replaced_base_cannot_publish_from_an_old_card(review):
    uri, rid = await new_draft()
    await review.publish(TOKEN, OWNER, rid, await review.preview(TOKEN, OWNER, rid))
    api = TeamKnowledge()
    first, second = [
        (await api.propose(uri, text, actor=GOOGLE_DELEGATION_EMAIL)).split("?revision=")[1]
        for text in ("a new version", "competing version")
    ]
    stale = await review.preview(TOKEN, OWNER, first)
    await review.publish(TOKEN, OWNER, second, await review.preview(TOKEN, OWNER, second))
    with pytest.raises(ValidationError, match="changed"):
        await review.publish(TOKEN, OWNER, first, stale)
    assert await api.read(uri) == "competing version"
