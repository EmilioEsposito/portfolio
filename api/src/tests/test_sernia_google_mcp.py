"""Delegation, content parity and outbound effects on each agent dispatch path."""

import asyncio
import base64
import json
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastmcp import FastMCP
from pydantic_ai import ApprovalRequired
from sernia_mcp.core.google import drive, gmail
from sernia_mcp.core.google.calendar import CalendarReads

from api.src.sernia_ai.deps import SerniaDeps
from api.src.sernia_ai.tools import data_export, local_mcp
from api.src.sernia_ai.tools import google_tools as google

pytestmark = pytest.mark.asyncio


@pytest.fixture
def actor(tmp_path):
    return SerniaDeps(
        db_session=None,  # type: ignore[arg-type]
        conversation_id="qa-calendar",
        user_identifier="user_test",
        user_name="Dana",
        user_email="dana@serniacapital.com",
        modality="web_chat",
        workspace_path=tmp_path,
    )


@pytest.fixture
def dispatches(monkeypatch):
    seen = []
    original = FastMCP.call_tool

    async def trace(self, name, arguments=None, **kwargs):
        if self.name == "sernia-agent-tool" and kwargs.get("run_middleware", True):
            (definition,) = await self.list_tools()
            assert definition.name == name
            inputs = definition.parameters["properties"]
            assert set(arguments) <= inputs.keys()
            assert (
                not {
                    "ctx",
                    "credentials",
                    "sender",
                    "user_email",
                    "user_email_account",
                    "mailbox",
                    "threading",
                    "actor",
                    "conversation_id",
                    "approved",
                }
                & inputs.keys()
            )
            seen.append(name)
        return await original(self, name, arguments, **kwargs)

    monkeypatch.setattr(FastMCP, "call_tool", trace)
    return seen


def _message(name):
    text = base64.urlsafe_b64encode(("Private to " + name + "." + "x" * 5050).encode()).decode()
    return {
        "id": "M1",
        "threadId": "T1",
        "payload": {
            "mimeType": "text/plain",
            "body": {"data": text},
            "headers": [
                {"name": "Subject", "value": "Message for " + name},
                {"name": "From", "value": name},
            ],
        },
    }


def _gmail(account):
    service = MagicMock()
    messages = service.users().messages()
    messages.list().execute.return_value = {"messages": [{"id": "M1", "threadId": "T1"}]}
    messages.get().execute.return_value = _message(account)
    service.users().threads().get().execute.return_value = {"messages": [_message(account)]}
    return service


async def test_concurrent_gmail_reads_bind_only_the_requested_mailbox(
    actor, dispatches, monkeypatch
):
    accounts = []

    def credentials(*, user_email, scopes):
        assert scopes == google.GMAIL_SCOPES
        accounts.append(user_email)
        return user_email

    async def summarize(text, limit):
        await asyncio.sleep(0)
        return f"{text[:150]} (summary at {limit})"

    monkeypatch.setattr(google, "get_delegated_credentials", credentials)
    monkeypatch.setattr(google, "get_gmail_service", _gmail)
    monkeypatch.setattr(google, "_summarize_if_long", summarize)

    async def read(selection):
        monkeypatch.setattr(local_mcp, "ENABLED", selection)

        async def participant(name, requested):
            ctx = SimpleNamespace(
                deps=replace(actor, user_email=name, user_identifier=name, conversation_id=name)
            )
            return await asyncio.gather(
                google.search_emails(ctx, "subject:request", requested),
                google.read_email(ctx, "M1", requested),
                google.read_email_thread(ctx, "T1", requested),
            )

        return await asyncio.gather(
            participant(actor.user_email, None),
            participant("jo@serniacapital.com", None),
            participant(actor.user_email, "all@serniacapital.com"),
        )

    direct = await read(frozenset())
    assert not dispatches
    via_mcp = await read(local_mcp.GOOGLE_READS)
    assert via_mcp == direct
    for results, account in zip(
        via_mcp, [actor.user_email, "jo@serniacapital.com", "all@serniacapital.com"], strict=True
    ):
        assert accounts.count(account) == 6
        assert all(account in item for item in results)
        assert "summary at 5000" in results[1] and "summary at 3000" in results[2]
    assert set(dispatches) == {
        "google_search_emails",
        "google_read_email",
        "google_read_email_thread",
    }

    # A connector still uses its configured subject and never calls an agent model.
    monkeypatch.setattr(gmail, "get_delegated_credentials", lambda **kw: kw["user_email"])
    monkeypatch.setattr(gmail, "get_gmail_service", _gmail)
    remote = await gmail.read_email_thread_core("T1", user_email="connector@serniacapital.com")
    assert (
        "connector@serniacapital.com" in remote
        and "truncated" in remote
        and "summary at" not in remote
    )


async def test_google_drive_calendar_and_agent_only_export(actor, dispatches, monkeypatch):
    ctx = SimpleNamespace(deps=actor)
    credentials = MagicMock(side_effect=lambda **kw: kw["user_email"])
    monkeypatch.setattr(google, "get_delegated_credentials", credentials)
    records = []

    def build(api, version, credentials):
        assert credentials == actor.user_email
        service = MagicMock()
        service.files().list().execute.return_value = {
            "files": [{"id": "file", "name": "Example PDF", "mimeType": "application/pdf"}]
        }
        service.files().get().execute.return_value = {
            "name": "Briefing",
            "mimeType": "application/vnd.google-apps.document",
        }
        service.documents().get().execute.return_value = {
            "title": "Briefing",
            "body": {
                "content": [{"paragraph": {"elements": [{"textRun": {"content": "A" * 9000}}]}}]
            },
        }
        service.spreadsheets().get().execute.return_value = {
            "sheets": [
                {
                    "properties": {
                        "title": "Rental Notes",
                        "gridProperties": {"rowCount": 1000, "columnCount": 26},
                    }
                }
            ]
        }
        return service

    monkeypatch.setattr(drive, "build", build)

    def read_values(creds, url, limit):
        assert creds == actor.user_email and limit == drive._SHEET_BYTES
        values = [["Unit", "Status"], *[[str(row), "ready"] for row in range(104)]]
        return json.dumps({"values": values}).encode()

    monkeypatch.setattr(drive, "_read_limited", read_values)
    loop = asyncio.get_running_loop()

    def export(conversation, name, *, headers, rows):
        assert asyncio.get_running_loop() is loop
        records.append((conversation, name, headers, rows))
        return None, len(rows)

    monkeypatch.setattr(data_export, "write_dataset", export)
    cal = MagicMock()
    cal.events().list().execute.return_value = {
        "items": [
            {"start": {"date": "2027-01-01"}, "end": {"date": "2027-01-02"}, "summary": "Day off"}
        ]
    }
    calendar = AsyncMock(return_value=cal)
    monkeypatch.setattr(google, "get_calendar_service", calendar)

    async def read(selection):
        monkeypatch.setattr(local_mcp, "ENABLED", selection)
        return await asyncio.gather(
            google.search_drive(ctx, "Briefing"),
            google.read_google_doc(ctx, "file"),
            google.read_drive_pdf(ctx, "file"),
            google.read_google_sheet(ctx, "file", sheet_name="Rental Notes", range="A1:B105"),
            google.list_calendar_events(
                ctx, days_behind=1, user_email_account="all@serniacapital.com"
            ),
        )

    direct = await read(frozenset())
    assert not dispatches
    result = await read(local_mcp.GOOGLE_READS)
    assert result == direct and set(dispatches) == local_mcp.GOOGLE_READS - {
        "google_search_emails",
        "google_read_email",
        "google_read_email_thread",
    }
    assert "Example PDF" in result[0]
    assert result[1] == result[2] and result[1].endswith("...(truncated)")
    assert "Dataset saved" in result[3] and "showing 100 of 104" in result[3]
    assert "Day off" in result[4]
    assert len(records) == 2 and records[0] == records[1] and records[1][0] == actor.conversation_id
    assert len(records[1][3]) == 104
    assert calendar.await_count == 2
    calendar.assert_awaited_with(user_email="all@serniacapital.com")
    monkeypatch.setattr(drive, "get_delegated_credentials", credentials)
    remote = await drive.read_google_sheet_core(
        "file", user_email=actor.user_email, sheet_name="Rental Notes"
    )
    assert "Dataset saved" not in remote and len(records) == 2
    assert "showing 100 of 104" in remote


@pytest.mark.parametrize(
    "month,day,before,after", [(3, 13, "-05:00", "-04:00"), (11, 6, "-04:00", "-05:00")]
)
async def test_calendar_uses_the_bound_eastern_clock(actor, monkeypatch, month, day, before, after):
    service = MagicMock()
    service.events().list().execute.return_value = {"items": []}
    start = datetime(2027, month, day, 13, tzinfo=ZoneInfo("America/New_York"))
    calendars = CalendarReads(AsyncMock(return_value=service), lambda: start)
    for selection in [frozenset(), local_mcp.GOOGLE_READS]:
        monkeypatch.setattr(local_mcp, "ENABLED", selection)
        await local_mcp.call_tool(
            SimpleNamespace(deps=actor), calendars.google_list_calendar_events, days_ahead=2
        )
        window = service.events().list.call_args.kwargs
        assert window["timeMin"].endswith("00:00:00" + before)
        assert window["timeMax"].endswith("13:00:00" + after)


async def test_mail_writes_keep_delegation_and_gate_before_dispatch(actor, dispatches, monkeypatch):
    submit = AsyncMock(return_value={"id": "M-sent"})
    save = AsyncMock(return_value={"id": "draft-1", "message": {"threadId": "thread-1"}})
    headers = {"thread_id": "thread-1", "in_reply_to": "M-prev", "references": "M-prev"}

    async def lookup(message_id, mailbox, **kwargs):
        return headers if mailbox == google.SHARED_EXTERNAL_EMAIL else {}

    monkeypatch.setattr(google, "_get_threading_headers", lookup)
    monkeypatch.setattr(google, "get_delegated_credentials", lambda **kw: kw["user_email"])
    monkeypatch.setattr(google, "_send_email", submit)
    monkeypatch.setattr(google, "_save_draft", save)
    external = ["prospect@example.org"]

    async def run(selection):
        submit.reset_mock()
        save.reset_mock()
        monkeypatch.setattr(local_mcp, "ENABLED", selection)
        ctx = SimpleNamespace(deps=actor, tool_call_approved=False)
        with pytest.raises(ApprovalRequired):
            await google.send_email(ctx, external, "Notice", "Draft")
        submit.assert_not_awaited()
        assert not dispatches
        result = await google.save_email_draft(
            ctx,
            external,
            "Re: Notice",
            "Body",
            body_html="<p>Body</p>",
            reply_to_message_id="M-prev",
            draft_id="draft-1",
        )
        assert "Draft replaced" in result and "#all/thread-1" in result
        assert (
            save.await_args.kwargs["sender"]
            == save.await_args.kwargs["credentials"]
            == google.SHARED_EXTERNAL_EMAIL
        )
        assert save.await_args.kwargs["message_html"] == "<p>Body</p>"
        assert save.await_args.kwargs["thread_id"] == "thread-1"
        submit.assert_not_awaited()
        await google.send_email(ctx, [actor.user_email], "Internal", "Internal text")
        assert submit.await_args.kwargs["credentials"] == actor.user_email
        ctx.tool_call_approved = True
        await google.send_email(ctx, external, "Re: Notice", "Body", reply_to_message_id="M-prev")
        assert submit.await_args.kwargs["credentials"] == google.SHARED_EXTERNAL_EMAIL
        assert submit.await_args.kwargs["sender"] == actor.user_email
        assert submit.await_args.kwargs["thread_id"] == "thread-1"
        assert submit.await_count == 2 and save.await_count == 1
        return result, list(submit.await_args_list), list(save.await_args_list)

    native = await run(frozenset())
    assert await run(local_mcp.GOOGLE_WRITES) == native
    assert dispatches == ["google_save_email_draft", "google_send_email", "google_send_email"]


@pytest.mark.parametrize("selection", [frozenset(), local_mcp.GOOGLE_WRITES])
async def test_rich_approval_reaches_gmail_only_with_the_reviewed_body(
    actor, dispatches, monkeypatch, selection
):
    import email

    from fastapi import HTTPException

    from api.src.google.gmail import service

    mailbox = MagicMock()
    send = mailbox.users.return_value.messages.return_value.send
    send.return_value.execute.return_value = {"id": "sent"}
    monkeypatch.setattr(local_mcp, "ENABLED", selection)
    monkeypatch.setattr(service, "get_gmail_service", lambda credentials: mailbox)
    monkeypatch.setattr(
        google,
        "get_delegated_credentials",
        lambda **kw: SimpleNamespace(scopes=["https://mail.google.com"]),
    )
    ctx = SimpleNamespace(deps=actor, tool_call_approved=True)
    args = (ctx, ["person@example.org"], "Notice", "Other words")
    with pytest.raises(HTTPException) as error:
        await google.send_email(*args, body_html="<head><title>Empty</title></head>")
    assert error.value.status_code == 422
    send.assert_not_called()
    await google.send_email(*args, body_html="<p>Reviewed</p>")
    send.assert_called_once()
    raw = base64.urlsafe_b64decode(send.call_args.kwargs["body"]["raw"])
    parts = email.message_from_bytes(raw).get_payload()
    assert [p.get_payload(decode=True).decode() for p in parts] == ["Reviewed", "<p>Reviewed</p>"]
    assert dispatches == (["google_send_email"] * 2 if selection else [])


async def test_no_provider_lookup_without_a_run(actor, monkeypatch):
    monkeypatch.setattr(local_mcp, "ENABLED", local_mcp.GOOGLE_READS | local_mcp.GOOGLE_WRITES)
    lookup = AsyncMock()
    monkeypatch.setattr(google, "_get_threading_headers", lookup)
    credentials = MagicMock()
    monkeypatch.setattr(google, "get_delegated_credentials", credentials)
    ctx = SimpleNamespace(deps=replace(actor, conversation_id=""), tool_call_approved=True)
    with pytest.raises(PermissionError):
        await google.search_emails(ctx, "synthetic")
    with pytest.raises(PermissionError):
        await google.save_email_draft(ctx, [], "test", "test", reply_to_message_id="id")
    with pytest.raises(PermissionError):
        await google.send_email(ctx, [actor.user_email], "test", "test", reply_to_message_id="id")
    lookup.assert_not_awaited()
    credentials.assert_not_called()
