"""Saving an email as a Gmail draft: the Gmail call and the agent's tool.

A draft is never sent, so the tool has no approval gate. What it must get
right is where the draft lands: the user's own mailbox for a new email, and
for a reply the mailbox and thread that hold the message being answered.
"""

import base64
import email
import os
import re
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from googleapiclient.errors import HttpError

from api.src.google.common.config import SHARED_EXTERNAL_EMAIL
from api.src.google.gmail import service as gmail_service
from api.src.google.gmail import threading as gmail_threading
from api.src.sernia_ai.tools import google_tools

USER = "emilio@serniacapital.com"
TENANT = "tenant@example.com"
THREADING = {
    "thread_id": "thread-1",
    "in_reply_to": "<orig@example.com>",
    "references": "<older@example.com> <orig@example.com>",
}


def _http_error(status: int) -> HttpError:
    return HttpError(SimpleNamespace(status=status, reason="nope"), b"{}")


def _decoded(gmail_message: dict) -> email.message.Message:
    return email.message_from_bytes(base64.urlsafe_b64decode(gmail_message["raw"]))


# ---------------------------------------------------------------------------
# The Gmail call
# ---------------------------------------------------------------------------


@pytest.fixture
def drafts(monkeypatch):
    """Gmail's drafts resource; ``create`` and ``update`` answer a saved draft."""
    drafts = MagicMock()
    saved = {"id": "r-1", "message": {"id": "m-1", "threadId": "thread-1"}}
    drafts.create.return_value.execute.return_value = saved
    drafts.update.return_value.execute.return_value = saved
    service = MagicMock()
    service.users.return_value.drafts.return_value = drafts
    monkeypatch.setattr(gmail_service, "get_gmail_service", lambda _credentials: service)
    return drafts


class TestSaveDraft:
    @pytest.mark.asyncio
    async def test_creates_a_draft_and_sends_nothing(self, drafts):
        result = await gmail_service.save_draft(
            to=TENANT,
            cc="partner@example.com",
            subject="Lease renewal",
            message_text="Hi there",
            sender=USER,
            credentials=object(),
        )
        assert result["id"] == "r-1"
        drafts.update.assert_not_called()
        call = drafts.create.call_args.kwargs
        assert call["userId"] == "me"
        message = _decoded(call["body"]["message"])
        assert message["to"] == TENANT
        assert message["cc"] == "partner@example.com"
        assert message["from"] == USER
        assert message["subject"] == "Lease renewal"
        # Built like a sent email: the text and an HTML part with the same words.
        assert [part.get_content_type() for part in message.get_payload()] == [
            "text/plain",
            "text/html",
        ]
        assert "threadId" not in call["body"]["message"]

    @pytest.mark.asyncio
    async def test_drafts_keep_their_editable_text_when_html_is_empty(self, drafts):
        await gmail_service.save_draft(
            to=TENANT,
            subject="Notice",
            message_text="Editable",
            sender=USER,
            credentials=object(),
            message_html="<head><title>Empty</title></head>",
        )
        message = _decoded(drafts.create.call_args.kwargs["body"]["message"])
        assert all("Editable" in p.get_payload(decode=True).decode() for p in message.get_payload())

    @pytest.mark.asyncio
    async def test_a_draft_may_have_no_recipient_yet(self, drafts):
        await gmail_service.save_draft(
            to="", subject="Idea", message_text="Later", sender=USER, credentials=object()
        )
        message = _decoded(drafts.create.call_args.kwargs["body"]["message"])
        assert message["to"] is None and message["cc"] is None

    @pytest.mark.asyncio
    async def test_a_reply_draft_carries_the_thread(self, drafts):
        await gmail_service.save_draft(
            to=TENANT,
            subject="Re: Lease renewal",
            message_text="Sounds good",
            sender=USER,
            credentials=object(),
            **THREADING,
        )
        body = drafts.create.call_args.kwargs["body"]["message"]
        assert body["threadId"] == "thread-1"
        message = _decoded(body)
        assert message["In-Reply-To"] == THREADING["in_reply_to"]
        assert message["References"] == THREADING["references"]

    @pytest.mark.asyncio
    async def test_a_draft_id_replaces_that_draft(self, drafts):
        await gmail_service.save_draft(
            to=TENANT,
            subject="Lease renewal",
            message_text="Second try",
            sender=USER,
            credentials=object(),
            draft_id="r-1",
        )
        drafts.create.assert_not_called()
        call = drafts.update.call_args.kwargs
        assert call["id"] == "r-1" and call["userId"] == "me"
        assert "Second try" in _decoded(call["body"]["message"]).get_payload()[0].get_payload()


# ---------------------------------------------------------------------------
# Looking a message up in a mailbox that may not hold it
# ---------------------------------------------------------------------------


class TestMissingMessageLogging:
    @pytest.fixture
    def not_found(self, monkeypatch):
        service = MagicMock()
        get = service.users.return_value.messages.return_value.get
        get.return_value.execute.side_effect = _http_error(404)
        monkeypatch.setattr(gmail_threading, "get_gmail_service", lambda _credentials: service)
        monkeypatch.setattr(gmail_threading, "get_delegated_credentials", lambda *a, **k: object())

    @pytest.mark.asyncio
    async def test_a_miss_the_caller_expects_is_not_an_exception(self, not_found, monkeypatch):
        import logfire

        exception = MagicMock()
        monkeypatch.setattr(logfire, "exception", exception)
        assert await gmail_threading._get_threading_headers("m-1", USER, missing_ok=True) == {}
        exception.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_miss_is_still_an_exception_for_every_other_caller(
        self, not_found, monkeypatch
    ):
        import logfire

        exception = MagicMock()
        monkeypatch.setattr(logfire, "exception", exception)
        assert await gmail_threading._get_threading_headers("m-1", USER) == {}
        exception.assert_called_once()


# ---------------------------------------------------------------------------
# The agent's tool
# ---------------------------------------------------------------------------


def _ctx() -> SimpleNamespace:
    # tool_call_approved is False throughout: the tool must never ask for it.
    return SimpleNamespace(
        tool_call_approved=False,
        deps=SimpleNamespace(user_email=USER, conversation_id="conv-1"),
    )


@pytest.fixture
def mailboxes(monkeypatch):
    """Which mailbox each Gmail credential was asked for, in order."""
    asked: list[str] = []

    def credentials(user_email: str, scopes: list[str]) -> str:
        asked.append(user_email)
        return f"credentials:{user_email}"

    monkeypatch.setattr(google_tools, "get_delegated_credentials", credentials)
    return asked


@pytest.fixture
def save(monkeypatch, mailboxes):
    save = AsyncMock(return_value={"id": "r-1", "message": {"id": "m-1", "threadId": "thread-9"}})
    monkeypatch.setattr(google_tools, "_save_draft", save)
    return save


@pytest.fixture
def lookup(monkeypatch):
    """Where the message being replied to is found: nowhere, until a test says."""
    found: dict[str, dict] = {}

    async def headers(message_id: str, mailbox: str, *, missing_ok: bool = False) -> dict:
        assert missing_ok, "a miss while looking for the mailbox must not page"
        return dict(found.get(mailbox, {}))

    monkeypatch.setattr(google_tools, "_get_threading_headers", headers)
    return found


class TestSaveEmailDraftTool:
    @pytest.mark.asyncio
    async def test_an_external_draft_is_saved_without_approval(self, save, mailboxes):
        result = await google_tools.save_email_draft(
            _ctx(), [TENANT], "Lease renewal", "Hi there", cc=["partner@example.com"]
        )
        kwargs = save.await_args.kwargs
        assert mailboxes == [USER]
        assert kwargs["credentials"] == f"credentials:{USER}"
        assert kwargs["sender"] == USER
        assert kwargs["to"] == TENANT and kwargs["cc"] == "partner@example.com"
        assert kwargs["draft_id"] is None and kwargs["message_html"] is None
        assert "thread_id" not in kwargs
        assert f"Draft saved in {USER} (draft ID: r-1)" in result
        assert "Nothing was sent" in result
        assert "https://mail.google.com/mail/?authuser=emilio%40serniacapital.com#drafts" in result

    @pytest.mark.asyncio
    async def test_another_mailbox_can_be_named(self, save, mailboxes):
        result = await google_tools.save_email_draft(
            _ctx(), [TENANT], "Notice", "Hi", user_email_account=SHARED_EXTERNAL_EMAIL
        )
        assert mailboxes == [SHARED_EXTERNAL_EMAIL]
        assert save.await_args.kwargs["sender"] == SHARED_EXTERNAL_EMAIL
        assert f"Draft saved in {SHARED_EXTERNAL_EMAIL}" in result

    @pytest.mark.asyncio
    async def test_no_recipient_is_allowed(self, save):
        await google_tools.save_email_draft(_ctx(), [], "Idea", "Later")
        assert save.await_args.kwargs["to"] == "" and save.await_args.kwargs["cc"] is None

    @pytest.mark.asyncio
    async def test_a_reply_is_saved_in_the_mailbox_that_holds_the_message(
        self, save, mailboxes, lookup
    ):
        lookup[SHARED_EXTERNAL_EMAIL] = THREADING
        result = await google_tools.save_email_draft(
            _ctx(), [TENANT], "Re: Lease renewal", "Sounds good", reply_to_message_id="m-0"
        )
        kwargs = save.await_args.kwargs
        assert mailboxes == [SHARED_EXTERNAL_EMAIL]
        assert kwargs["sender"] == SHARED_EXTERNAL_EMAIL
        assert {k: kwargs[k] for k in THREADING} == THREADING
        assert f"Draft saved in {SHARED_EXTERNAL_EMAIL}" in result
        assert "authuser=all%40serniacapital.com#all/thread-9" in result

    @pytest.mark.asyncio
    async def test_a_reply_prefers_the_users_own_mailbox(self, save, mailboxes, lookup):
        lookup[USER] = THREADING
        lookup[SHARED_EXTERNAL_EMAIL] = {**THREADING, "thread_id": "other"}
        await google_tools.save_email_draft(
            _ctx(), [TENANT], "Re: Lease renewal", "Sounds good", reply_to_message_id="m-0"
        )
        assert mailboxes == [USER]
        assert save.await_args.kwargs["thread_id"] == "thread-1"

    @pytest.mark.asyncio
    async def test_a_reply_to_a_message_nobody_holds_saves_nothing(self, save, lookup):
        result = await google_tools.save_email_draft(
            _ctx(), [TENANT], "Re: Lease renewal", "Sounds good", reply_to_message_id="bogus"
        )
        save.assert_not_called()
        assert result.startswith("No draft was saved: message bogus was not found")
        assert USER in result and SHARED_EXTERNAL_EMAIL in result

    @pytest.mark.asyncio
    async def test_a_draft_id_replaces_the_draft(self, save):
        result = await google_tools.save_email_draft(
            _ctx(), [TENANT], "Lease renewal", "Shorter", draft_id="r-1"
        )
        assert save.await_args.kwargs["draft_id"] == "r-1"
        assert f"Draft replaced in {USER}" in result

    @pytest.mark.asyncio
    async def test_a_draft_that_is_gone_is_reported_not_raised(self, save):
        save.side_effect = _http_error(404)
        result = await google_tools.save_email_draft(
            _ctx(), [TENANT], "Lease renewal", "Shorter", draft_id="r-gone"
        )
        assert result.startswith("No draft was saved: draft r-gone was not found")

    @pytest.mark.asyncio
    async def test_any_other_gmail_failure_is_raised(self, save):
        save.side_effect = _http_error(500)
        with pytest.raises(HttpError):
            await google_tools.save_email_draft(_ctx(), [TENANT], "Lease renewal", "Hi")


def test_the_general_agent_has_the_tool_under_its_prefixed_name():
    assert "save_email_draft" in google_tools.google_toolset.tools


# ---------------------------------------------------------------------------
# Live: real Gmail. Saves drafts in the test mailbox and deletes them again.
#   ./scripts/worktree-test.sh -m live api/src/tests/test_email_draft_tool.py -s
# ---------------------------------------------------------------------------


@pytest.mark.live
@pytest.mark.skipif(
    not os.environ.get("GOOGLE_SERVICE_ACCOUNT_CREDENTIALS"),
    reason="GOOGLE_SERVICE_ACCOUNT_CREDENTIALS not set",
)
@pytest.mark.asyncio
async def test_live_draft_is_saved_replaced_and_answered_in_its_thread():
    """A new draft, a revision of it, and a reply draft in the same thread.

    Nothing is sent: the drafts are addressed to the mailbox that holds them
    and are deleted at the end, whatever the test found.
    """
    from api.src.google.common.service_account_auth import get_delegated_credentials
    from api.src.google.gmail.threading import GMAIL_SCOPES

    drafts = (
        gmail_service.get_gmail_service(get_delegated_credentials(USER, GMAIL_SCOPES))
        .users()
        .drafts()
    )
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    subject = f"[Sernia AI test] draft tool {stamp}"
    saved: list[str] = []

    def draft_id(result: str) -> str:
        found = re.search(r"draft ID: ([^)\s]+)\)", result)
        assert found, result
        return found.group(1)

    try:
        first = await google_tools.save_email_draft(_ctx(), [USER], subject, "First try")
        saved.append(draft_id(first))
        assert f"Draft saved in {USER}" in first and "#drafts" in first

        second = await google_tools.save_email_draft(
            _ctx(), [USER], subject, "Second try\nhttps://example.com", draft_id=saved[0]
        )
        assert f"Draft replaced in {USER}" in second
        revised = drafts.get(userId="me", id=draft_id(second), format="full").execute()
        saved[0] = revised["id"]
        message = revised["message"]
        assert "DRAFT" in message["labelIds"]
        body = gmail_service.extract_email_body(message)
        assert "Second try" in body["text"] and "First try" not in body["text"]
        assert '<a href="https://example.com">' in body["html"]

        reply = await google_tools.save_email_draft(
            _ctx(), [USER], f"Re: {subject}", "A reply", reply_to_message_id=message["id"]
        )
        saved.append(draft_id(reply))
        answered = drafts.get(userId="me", id=saved[1], format="metadata").execute()
        assert answered["message"]["threadId"] == message["threadId"]
        assert f"#all/{message['threadId']}" in reply

        gone = await google_tools.save_email_draft(
            _ctx(), [USER], subject, "Third try", draft_id="r-0000000000000000000"
        )
        assert gone.startswith("No draft was saved: draft"), gone
        print(f"\n--- live drafts ok ---\n{first}\n{second}\n{reply}")
    finally:
        for each in saved:
            drafts.delete(userId="me", id=each).execute()
