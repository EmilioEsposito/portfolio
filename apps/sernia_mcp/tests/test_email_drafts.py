"""Saving an email as a Gmail draft: the vendored client, the core function and the tool.

A draft is never sent, so the tool has no approval card and works for a
client that cannot draw one. What it must get right is where the draft lands:
Gmail Drafts for a new email, and for a reply the thread that holds the
message being answered.
"""

from __future__ import annotations

import base64
import email
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from googleapiclient.errors import HttpError

from sernia_mcp.clients import gmail as gmail_client
from sernia_mcp.core.errors import ExternalServiceError, NotFoundError
from sernia_mcp.core.google import gmail as gmail_core
from sernia_mcp.core.types import EmailDraftResult

MAILBOX = "agent@serniacapital.com"
TENANT = "tenant@example.com"
SAVED = {"id": "r-1", "message": {"id": "m-1", "threadId": "thread-9"}}


def _http_error(status: int) -> HttpError:
    return HttpError(SimpleNamespace(status=status, reason="nope"), b"{}")


def _service(*, original: dict | Exception | None = None) -> MagicMock:
    """A Gmail service whose drafts save, and whose message lookup answers ``original``."""
    service = MagicMock()
    drafts = service.users.return_value.drafts.return_value
    drafts.create.return_value.execute.return_value = SAVED
    drafts.update.return_value.execute.return_value = SAVED
    get = service.users.return_value.messages.return_value.get.return_value.execute
    if isinstance(original, Exception):
        get.side_effect = original
    else:
        get.return_value = original
    return service


def _drafts(service: MagicMock) -> MagicMock:
    return service.users.return_value.drafts.return_value


def _decoded(call) -> email.message.Message:
    return email.message_from_bytes(base64.urlsafe_b64decode(call.kwargs["body"]["message"]["raw"]))


ORIGINAL = {
    "threadId": "thread-1",
    "payload": {
        "headers": [
            {"name": "Message-ID", "value": "<orig@example.com>"},
            {"name": "References", "value": "<older@example.com>"},
        ]
    },
}


# ---------------------------------------------------------------------------
# clients/gmail.py
# ---------------------------------------------------------------------------


def test_a_new_draft_is_created_with_both_body_parts():
    service = _service()
    result = gmail_client.save_draft_via_service(
        service,
        to=TENANT,
        cc="partner@example.com",
        subject="Lease renewal",
        message_text="Hi there\nhttps://example.com/lease",
        sender=MAILBOX,
    )
    assert result == SAVED
    _drafts(service).update.assert_not_called()
    call = _drafts(service).create.call_args
    assert call.kwargs["userId"] == "me"
    assert "threadId" not in call.kwargs["body"]["message"]
    message = _decoded(call)
    assert (message["to"], message["cc"], message["from"]) == (
        TENANT,
        "partner@example.com",
        MAILBOX,
    )
    assert message["subject"] == "Lease renewal"
    text, html = message.get_payload()
    assert (text.get_content_type(), html.get_content_type()) == ("text/plain", "text/html")
    assert '<a href="https://example.com/lease">' in html.get_payload(decode=True).decode()


def test_a_page_of_html_is_saved_as_the_body_content_alone():
    """Gmail keeps a <body>'s styles on a box around the message, indenting it."""
    service = _service()
    gmail_client.save_draft_via_service(
        service,
        to=TENANT,
        subject="Checklist",
        message_text="Hi Jane!",
        message_html=(
            "<!DOCTYPE html><html><head><style>p{color:red}</style></head>"
            '<body style="margin:0; padding:24px 32px; font-family:Arial; font-size:14px">'
            '<div style="max-width:600px; margin:0 auto; color:#333; direction:ltr">'
            '<p style="margin:0 0 14px;">Hi Jane!</p></div></body></html>'
        ),
        sender=MAILBOX,
    )
    _, html = _decoded(_drafts(service).create.call_args).get_payload()
    assert html.get_payload(decode=True).decode() == (
        '<div style="direction:ltr"><p style="margin:0 0 14px;">Hi Jane!</p></div>'
    )


def test_html_without_a_page_wrapper_is_saved_as_given():
    assert gmail_client.email_body_html("<p>Hi</p><ul><li>One<br></li></ul>") == (
        "<p>Hi</p><ul><li>One<br></li></ul>"
    )


def test_a_draft_may_have_no_recipient_yet():
    service = _service()
    gmail_client.save_draft_via_service(
        service, to="", subject="Idea", message_text="Later", sender=MAILBOX
    )
    message = _decoded(_drafts(service).create.call_args)
    assert message["to"] is None and message["cc"] is None


def test_a_draft_id_replaces_that_draft():
    service = _service()
    gmail_client.save_draft_via_service(
        service, to=TENANT, subject="S", message_text="Shorter", sender=MAILBOX, draft_id="r-1"
    )
    _drafts(service).create.assert_not_called()
    assert _drafts(service).update.call_args.kwargs["id"] == "r-1"


def test_reply_headers_come_from_the_message_being_answered():
    assert gmail_client.get_threading_headers(_service(original=ORIGINAL), "m-0") == {
        "thread_id": "thread-1",
        "in_reply_to": "<orig@example.com>",
        "references": "<older@example.com> <orig@example.com>",
    }


@pytest.mark.parametrize("status", [400, 404])
def test_a_message_the_mailbox_does_not_hold_has_no_reply_headers(status):
    assert gmail_client.get_threading_headers(_service(original=_http_error(status)), "x") is None


def test_any_other_lookup_failure_is_raised():
    with pytest.raises(HttpError):
        gmail_client.get_threading_headers(_service(original=_http_error(500)), "m-0")


# ---------------------------------------------------------------------------
# core/google/gmail.py
# ---------------------------------------------------------------------------


@pytest.fixture
def gmail(request):
    """The core's Gmail service, with ``ORIGINAL`` as the message any lookup finds."""
    service = _service(original=getattr(request, "param", ORIGINAL))
    with (
        patch.object(gmail_core, "get_gmail_service", return_value=service),
        patch.object(gmail_core, "get_delegated_credentials", return_value=MagicMock()) as creds,
    ):
        service.credentials_asked = creds
        yield service


@pytest.mark.asyncio
async def test_core_saves_a_new_draft_in_the_callers_mailbox(gmail):
    result = await gmail_core.save_email_draft_core(
        [TENANT], "Lease renewal", "Hi", user_email=MAILBOX, cc=["partner@example.com"]
    )
    assert gmail.credentials_asked.call_args.kwargs["user_email"] == MAILBOX
    message = _decoded(_drafts(gmail).create.call_args)
    assert (message["to"], message["cc"], message["from"]) == (
        TENANT,
        "partner@example.com",
        MAILBOX,
    )
    assert result == EmailDraftResult(
        mailbox=MAILBOX,
        draft_id="r-1",
        thread_id="thread-9",
        replaced=False,
        in_thread=False,
        link="https://mail.google.com/mail/?authuser=agent%40serniacapital.com#drafts",
    )


@pytest.mark.asyncio
async def test_core_saves_a_reply_in_the_thread_it_answers(gmail):
    result = await gmail_core.save_email_draft_core(
        [TENANT], "Re: Lease renewal", "Sounds good", user_email=MAILBOX, reply_to_message_id="m-0"
    )
    call = _drafts(gmail).create.call_args
    assert call.kwargs["body"]["message"]["threadId"] == "thread-1"
    message = _decoded(call)
    assert message["In-Reply-To"] == "<orig@example.com>"
    assert message["References"] == "<older@example.com> <orig@example.com>"
    assert result.in_thread
    assert result.link.endswith("#all/thread-9")


@pytest.mark.asyncio
@pytest.mark.parametrize("gmail", [_http_error(404)], indirect=True)
async def test_core_saves_nothing_when_the_message_to_answer_is_missing(gmail):
    with pytest.raises(NotFoundError, match="message bogus was not found"):
        await gmail_core.save_email_draft_core(
            [TENANT], "Re: x", "Hi", user_email=MAILBOX, reply_to_message_id="bogus"
        )
    _drafts(gmail).create.assert_not_called()


@pytest.mark.asyncio
async def test_core_replaces_a_draft_and_reports_one_that_is_gone(gmail):
    result = await gmail_core.save_email_draft_core(
        [TENANT], "S", "Shorter", user_email=MAILBOX, draft_id="r-1"
    )
    assert result.replaced and _drafts(gmail).update.call_args.kwargs["id"] == "r-1"

    _drafts(gmail).update.return_value.execute.side_effect = _http_error(404)
    with pytest.raises(NotFoundError, match="draft r-gone was not found"):
        await gmail_core.save_email_draft_core(
            [TENANT], "S", "Shorter", user_email=MAILBOX, draft_id="r-gone"
        )


@pytest.mark.asyncio
async def test_core_reports_any_other_gmail_failure(gmail):
    _drafts(gmail).create.return_value.execute.side_effect = _http_error(500)
    with pytest.raises(ExternalServiceError, match="Gmail draft save failed"):
        await gmail_core.save_email_draft_core([TENANT], "S", "Hi", user_email=MAILBOX)


# ---------------------------------------------------------------------------
# The tool
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_tool_saves_a_draft_for_a_client_that_cannot_draw_cards(gmail):
    """An ordinary client, external recipient: saved at once, no card and no refusal."""
    from fastmcp import Client

    from sernia_mcp.server import mcp

    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        result = await client.call_tool(
            "google_save_email_draft",
            {"to": [TENANT], "subject": "Lease renewal", "body": "Hi there"},
        )

    annotations = tools["google_save_email_draft"].annotations
    assert annotations.read_only_hint is False and annotations.destructive_hint is False
    assert "reply_to_message_id" in tools["google_save_email_draft"].input_schema["properties"]
    text = result.content[0].text
    assert "Draft saved in" in text and "(draft ID: r-1)" in text
    assert "Nothing was sent" in text and "#drafts" in text
    _drafts(gmail).create.assert_called_once()
    gmail.users.return_value.messages.return_value.send.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("gmail", [_http_error(404)], indirect=True)
async def test_the_tool_says_why_nothing_was_saved(gmail):
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    from sernia_mcp.server import mcp

    async with Client(mcp) as client:
        with pytest.raises(ToolError, match="No draft was saved: message bogus"):
            await client.call_tool(
                "google_save_email_draft",
                {"to": [TENANT], "subject": "Re: x", "body": "Hi", "reply_to_message_id": "bogus"},
            )
