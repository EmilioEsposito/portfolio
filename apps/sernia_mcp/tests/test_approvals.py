"""Tests for the approval cards: who can reach the confirm tools, and what a click does.

Two kinds of client are used throughout:

  * a card client declares the MCP Apps extension, as Claude does. It is given
    the confirm tools, so it can forward a card's button press to them;
  * a plain client does not. For it the confirm tools do not exist and the
    entry tools refuse actions needing a card. Internal messages send immediately.

Covers:

  * every button on every card calls a tool the card client was given in
    ``tools/list``. A client forwards a card's call only to a listed tool, so
    this is the check that an Approve click can arrive at all;
  * a click carries out its decision once, and a card says "sent" only when
    the confirm tool returned;
  * the confirm tools raise whenever the decision was not carried out
    (unknown, already decided, expired, another user's, a failed send);
  * a plain client is not told the confirm tools exist and its request is
    never queued; a confirm tool acts only on a queued request, for the
    signed-in user who asked.

These run in memory. ``test_approvals_http.py`` runs the same flow through the
real app, its auth middleware and stateless HTTP, which is where a client's
declaration has to arrive on every request.

NOT covered (needs a real MCP Apps host): how a specific client draws the
card, and whether that client really keeps app-only tools from its model.
Sends are mocked; nothing leaves the process.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client, FastMCP
from fastmcp.apps.config import UI_EXTENSION_ID
from fastmcp.exceptions import ToolError
from mcp.client import advertise

from sernia_mcp.core import showing_bookings as showing_core
from sernia_mcp.core.errors import ExternalServiceError
from sernia_mcp.core.types import EmailSendResult, GroupSmsRouting, SmsResult, SmsRouting
from sernia_mcp.tools import approvals, playbooks, quo
from sernia_mcp.tools import showing_bookings as showing_tools

CONFIRM_TOOLS = {
    "_confirm_publish_playbook",
    "_confirm_send_sms",
    "_confirm_send_email",
    "_confirm_delete_quo_task",
    "_confirm_create_quo_contact",
    "_confirm_showing_book",
    "_confirm_showing_cancel",
}
ENTRY_TOOLS = {
    "publish_playbook",
    "quo_send_sms",
    "google_send_email",
    "quo_delete_task",
    "quo_create_contact",
    "showing_book",
    "showing_cancel",
}


@pytest.fixture(autouse=True)
def _clear_pending():
    """Each test starts with nothing waiting."""
    approvals._PENDING.clear()
    yield
    approvals._PENDING.clear()


def _server() -> FastMCP:
    server = FastMCP("test_sernia_mcp")
    server.add_provider(approvals.approvals_app)
    return server


@pytest_asyncio.fixture
async def card_client():
    """A client that declares MCP Apps, in the protocol production clients speak.

    Not run in the legacy protocol: that would pass here, where one in-memory
    session keeps what the client declared when it connected, and say nothing
    of production, where the stateless server treats such a client as plain.
    """
    async with Client(_server(), extensions=[advertise(UI_EXTENSION_ID, {})]) as connected:
        yield connected


@pytest_asyncio.fixture(params=["auto", "legacy"])
async def plain_client(request):
    """A client that does not draw cards."""
    async with Client(_server(), mode=request.param) as connected:
        yield connected


def _card_actions(value):
    """The tool calls a card's buttons make, as the renderer receives them."""
    if isinstance(value, dict):
        if value.get("action") == "toolCall":
            yield value
        for child in value.values():
            yield from _card_actions(child)
    elif isinstance(value, list):
        for child in value:
            yield from _card_actions(child)


def _buttons(value):
    if isinstance(value, dict):
        if isinstance(value.get("onClick"), list):
            yield value
        for child in value.values():
            yield from _buttons(child)
    elif isinstance(value, list):
        for child in value:
            yield from _buttons(child)


def _action(card, decision: str) -> dict:
    return next(
        action
        for action in _card_actions(card.structured_content)
        if action["arguments"]["decision"] == decision
    )


ROUTING = SmsRouting(
    contact_id="x",
    contact_name="Alice",
    is_internal=False,
    from_phone_id="y",
    line_name="Sernia Capital Team",
)
SMS_SENT = SmsResult(
    to_phone="+15551230000",
    contact_name="Alice",
    line_name="Sernia Capital Team",
    parts_sent=1,
    message_chars=5,
)
EMAIL_SENT = EmailSendResult(
    to=["outside@example.test"],
    subject="s",
    from_address="pat@serniacapital.com",
    message_id="TEST_ONLY",
)


@pytest.fixture
def upstream(monkeypatch):
    """Every upstream the cards touch, mocked. Returns the send mocks by kind."""
    monkeypatch.setattr(approvals, "resolve_sms_routing_core", AsyncMock(return_value=ROUTING))
    monkeypatch.setattr(
        approvals,
        "resolve_group_sms_routing_core",
        AsyncMock(
            return_value=GroupSmsRouting(
                phones=["+15551230000", "+15551230001"],
                recipient_names=["Alice", "Bob"],
                all_internal=False,
                from_phone_id="y",
                line_name="Sernia Capital Team",
            )
        ),
    )
    sends = {
        "sms": AsyncMock(return_value=SMS_SENT),
        "group": AsyncMock(return_value=SMS_SENT),
        "email": AsyncMock(return_value=EMAIL_SENT),
        "contact": AsyncMock(return_value="Contact created"),
    }
    monkeypatch.setattr(approvals, "create_contact_core", sends["contact"])
    monkeypatch.setattr(approvals, "send_sms_core", sends["sms"])
    monkeypatch.setattr(approvals, "send_group_sms_core", sends["group"])
    monkeypatch.setattr(approvals, "send_email_core", sends["email"])

    task_methods: list[str] = []

    def quo_api(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/tasks/TKtest"
        task_methods.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"title": "Call back"}})
        return httpx.Response(204)

    monkeypatch.setattr(
        quo,
        "build_quo_client",
        lambda: httpx.AsyncClient(
            base_url="https://quo.test", transport=httpx.MockTransport(quo_api)
        ),
    )
    sends["task_methods"] = task_methods

    # Showings: the API is mocked at the core functions; the tools need a signed-in token.
    monkeypatch.setattr(showing_tools, "_caller", lambda: "oat_test")
    monkeypatch.setattr(
        showing_core, "preview_booking", AsyncMock(return_value="Books Casey Morgan.")
    )
    monkeypatch.setattr(
        showing_core, "preview_cancellation", AsyncMock(return_value="Cancels the showing.")
    )
    sends["booking"] = AsyncMock(return_value="Booked Casey Morgan.")
    sends["cancellation"] = AsyncMock(return_value="Cancelled.")
    monkeypatch.setattr(showing_core, "book", sends["booking"])
    monkeypatch.setattr(showing_core, "cancel", sends["cancellation"])
    publish = AsyncMock(return_value="Published.")
    preview = AsyncMock(return_value="# Sample draft with {{ placeholder }}")
    backend = SimpleNamespace(preview=preview, publish=publish)
    monkeypatch.setattr(playbooks, "_connection", lambda: (backend, "oat_test", "owner"))
    sends["playbook"] = publish
    sends["preview"] = preview
    return sends


CARDS = {
    "playbook": ("publish_playbook", {"revision_id": "c" * 32}),
    "sms": ("quo_send_sms", {"to_phone": "+15551230000", "message": "hello"}),
    "group": (
        "quo_send_sms",
        {"to_phone": ["+15551230000", "+15551230001"], "message": "hello"},
    ),
    "email": (
        "google_send_email",
        {"to": ["outside@example.test"], "subject": "s", "body": "b"},
    ),
    "contact": (
        "quo_create_contact",
        {
            "first_name": "Dana",
            "last_name": "Example",
            "company": " sErNiA  cApItAl LLC ",
            "phone_numbers": [{"value": "+15551230000"}, {"value": "+15551230001"}],
            "tags": ["Test"],
            "role": "Staff",
            "custom_fields": [{"key": "a" * 24, "value": None}],
        },
    ),
    "task": ("quo_delete_task", {"task_id": "TKtest"}),
    "booking": (
        "showing_book",
        {"unit": "12-A", "start": "2027-04-14T16:00:00-04:00", "name": "Casey Morgan"},
    ),
    "cancellation": ("showing_cancel", {"showing_id": 7}),
}


# ------------------------------------------------- a click can reach the server


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(CARDS))
async def test_every_button_calls_a_tool_the_client_was_given(card_client, upstream, kind):
    """A client forwards a card's call only to a tool from ``tools/list``.

    This failed from the FastMCP 4 upgrade until the fix: the buttons called
    ``<hash>_confirm_...``, which no client was ever given, so no Approve
    click reached the server.
    """
    listed = {tool.name: tool for tool in await card_client.list_tools()}

    card = await card_client.call_tool(*CARDS[kind])

    called = {action["tool"] for action in _card_actions(card.structured_content)}
    assert len(called) == 1 and called <= CONFIRM_TOOLS
    (name,) = called
    assert name in listed
    # Marked for the card only, which is what tells the client to keep it from its model.
    assert listed[name].meta["ui"]["visibility"] == ["app"]


@pytest.mark.asyncio
async def test_a_card_client_is_given_the_entry_and_the_confirm_tools(card_client):
    names = {tool.name for tool in await card_client.list_tools()}

    assert ENTRY_TOOLS | CONFIRM_TOOLS <= names


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(CARDS))
async def test_a_card_says_done_only_when_the_confirm_tool_returned(card_client, upstream, kind):
    card = await card_client.call_tool(*CARDS[kind])

    buttons = list(_buttons(card.structured_content))
    assert len(buttons) == 2
    for button in buttons:
        first, call = button["onClick"]
        assert first["action"] == "setState"  # both buttons go dead on the first click
        assert call["action"] == "toolCall"
        assert call["onSuccess"]["action"] == "showToast"
        failed = call["onError"]
        assert failed["variant"] == "error"
        # Holds whether or not anything went out: a long text can fail after its first part.
        assert failed["message"] in (
            "The send did not complete",
            "The deletion was not confirmed",
            "Contact creation was not confirmed",
            "The booking did not complete",
            "The cancellation did not complete",
            "Publication was not confirmed",
        )
        # The reason, from the confirm tool or from the client if the call never arrived.
        # Prefab fills $error only in a string that is nothing else, so it stands alone.
        assert failed["description"] == "{{ $error }}"
        assert button["disabled"] == "{{ decided }}"


# ----------------------------------------------------- a click decides once


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["sms", "group", "email"])
@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_click_carries_out_its_decision_once(card_client, upstream, kind, decision):
    card = await card_client.call_tool(*CARDS[kind])
    upstream[kind].assert_not_awaited()
    action = _action(card, decision)
    pending_id = action["arguments"]["pending_id"]
    assert pending_id in approvals._PENDING

    said = await card_client.call_tool(action["tool"], action["arguments"])

    sent = 1 if decision == "approve" else 0
    assert ("sent" in said.data) if sent else said.data.startswith("Cancelled")
    assert pending_id not in approvals._PENDING
    assert upstream[kind].await_count == sent
    with pytest.raises(ToolError, match="already decided"):
        await card_client.call_tool(action["tool"], action["arguments"])
    assert upstream[kind].await_count == sent


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(CARDS))
async def test_injected_storage_handles_rejection_for_every_card(
    card_client, upstream, monkeypatch, kind
):
    """All pending records round-trip through JSON. A rejection consumes the request."""
    storage = AsyncMock()
    monkeypatch.setattr(approvals.persistence, "approval_store", storage)
    token = SimpleNamespace(claims={"sub": "user_1", "email": "Owner@example.test"})
    monkeypatch.setattr(approvals, "get_access_token", lambda: token)
    card = await card_client.call_tool(*CARDS[kind])
    rejected = _action(card, "reject")
    pending_id, record = storage.put.await_args.args
    assert pending_id == rejected["arguments"]["pending_id"]
    assert record["owner"] == "user_1:owner@example.test"
    assert storage.put.await_args.kwargs == {"ttl": approvals._PENDING_TTL_SECONDS}
    assert not approvals._PENDING
    storage.take.side_effect = [json.loads(json.dumps(record)), None]
    await card_client.call_tool(rejected["tool"], rejected["arguments"])
    storage.take.assert_awaited_once_with(pending_id, kind=record["type"], owner=record["owner"])
    replay = _action(card, "approve")
    with pytest.raises(ToolError, match="already decided"):
        await card_client.call_tool(replay["tool"], replay["arguments"])
    if kind == "task":
        assert upstream["task_methods"] == ["GET"]
    else:
        upstream[kind].assert_not_awaited()


@pytest.mark.asyncio
async def test_storage_failure_never_falls_back_to_memory(card_client, upstream, monkeypatch):
    storage = AsyncMock()
    monkeypatch.setattr(approvals.persistence, "approval_store", storage)
    token = SimpleNamespace(claims={"email": "owner@example.test"})
    monkeypatch.setattr(approvals, "get_access_token", lambda: token)
    with pytest.raises(ToolError, match="Sign in"):
        await card_client.call_tool(*CARDS["email"])
    storage.put.assert_not_awaited()
    token.claims["sub"] = "user_1"
    storage.put.side_effect = RuntimeError("sensitive detail")
    with pytest.raises(ToolError, match=r"Could not save.*later[.]$"):
        await card_client.call_tool(*CARDS["email"])
    assert not approvals._PENDING
    storage.put.side_effect = None
    card = await card_client.call_tool(*CARDS["email"])
    action = _action(card, "approve")
    storage.take.side_effect = TimeoutError("sensitive detail")
    with pytest.raises(ToolError, match=r"Could not verify.*taken[.]$"):
        await card_client.call_tool(action["tool"], action["arguments"])
    upstream["email"].assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["sms", "email"])
async def test_a_send_that_fails_is_reported_as_failed(card_client, upstream, kind):
    """The confirm tool raises, so the card shows the reason and never "sent"."""
    upstream[kind].side_effect = ExternalServiceError("upstream said no")
    card = await card_client.call_tool(*CARDS[kind])
    action = _action(card, "approve")

    with pytest.raises(ToolError, match=r"The send failed: upstream said no$"):
        await card_client.call_tool(action["tool"], action["arguments"])


@pytest.mark.asyncio
async def test_a_long_text_that_fails_part_way_says_some_of_it_went_out(card_client, upstream):
    """Its earlier parts were delivered, so "not sent" would be false and a retry would repeat them."""
    upstream["sms"].side_effect = ExternalServiceError("Quo API HTTP 500 on part 2: no")
    long_text = "A sentence that fills the text. " * 20  # over the split threshold
    card = await card_client.call_tool(
        "quo_send_sms", {"to_phone": "+15551230000", "message": long_text}
    )
    action = _action(card, "approve")

    with pytest.raises(ToolError, match=r"on part 2.*any part before the one named was sent"):
        await card_client.call_tool(action["tool"], action["arguments"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["sms", "group", "email"])
async def test_only_the_user_who_asked_can_decide(card_client, upstream, monkeypatch, kind):
    card = await card_client.call_tool(*CARDS[kind])
    action = _action(card, "approve")
    monkeypatch.setattr(approvals, "_signed_in_user", lambda: "other@example.test")

    with pytest.raises(ToolError, match="another user"):
        await card_client.call_tool(action["tool"], action["arguments"])

    upstream[kind].assert_not_awaited()
    assert action["arguments"]["pending_id"] in approvals._PENDING  # left for the user who asked


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject", "expired", "different_user"])
async def test_quo_task_deletion_card(card_client, upstream, monkeypatch, decision):
    methods = upstream["task_methods"]
    card = await card_client.call_tool(*CARDS["task"])
    assert methods == ["GET"]
    action = _action(card, "reject" if decision == "reject" else "approve")
    args = action["arguments"]
    if decision == "expired":
        approvals._PENDING[args["pending_id"]]["created_at"] -= approvals._PENDING_TTL_SECONDS + 1
        with pytest.raises(ToolError, match="expired"):
            await card_client.call_tool(action["tool"], args)
    elif decision == "different_user":
        monkeypatch.setattr(approvals, "_signed_in_user", lambda: "other@example.test")
        with pytest.raises(ToolError, match="another user"):
            await card_client.call_tool(action["tool"], args)
        assert methods == ["GET"]
        assert args["pending_id"] in approvals._PENDING  # left for the user who asked
        return
    else:
        await card_client.call_tool(action["tool"], args)
    with pytest.raises(ToolError, match="already decided"):
        await card_client.call_tool(action["tool"], args)
    assert methods == (["GET", "DELETE"] if decision == "approve" else ["GET"])


# ------------------------------------------------ a client that cannot show a card


class TestAPlainClient:
    """A client that does not draw cards is not told of the confirm tools and can queue nothing."""

    @pytest.mark.asyncio
    async def test_is_given_the_entry_tools_only(self, plain_client):
        names = {tool.name for tool in await plain_client.list_tools()}

        assert ENTRY_TOOLS <= names
        assert not names & CONFIRM_TOOLS

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", sorted(CONFIRM_TOOLS))
    async def test_a_confirm_tool_does_nothing_without_a_queued_request(self, plain_client, name):
        """It is callable, so a forwarded click is never lost, and useless without a card's id."""
        with pytest.raises(ToolError, match="unknown or already decided"):
            await plain_client.call_tool(name, {"pending_id": "guess", "decision": "approve"})

    @pytest.mark.asyncio
    async def test_cannot_decide_another_user_s_request(self, plain_client, upstream):
        approvals._PENDING["pid"] = {
            "type": "sms",
            "owner": "pat@serniacapital.com",
            "to_phone": "+15551230000",
            "message": "hello",
            "created_at": time.time(),
        }

        with pytest.raises(ToolError, match="another user"):
            await plain_client.call_tool(
                "_confirm_send_sms", {"pending_id": "pid", "decision": "approve"}
            )

        assert "pid" in approvals._PENDING
        upstream["sms"].assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", list(CARDS))
    async def test_is_refused_before_anything_is_queued(self, plain_client, upstream, kind):
        with pytest.raises(ToolError, match="this client cannot show one"):
            await plain_client.call_tool(*CARDS[kind])

        assert approvals._PENDING == {}
        assert upstream["task_methods"] == []


# ----------------------------------------------------------- the confirm tools


class TestConfirmSendSms:
    def pending(self, **more) -> None:
        approvals._PENDING["pid"] = {
            "type": "sms",
            "owner": "local",
            "to_phone": "+15551230001",
            "message": "hi",
            "contact_name": "Alice",
            "is_internal": True,
            "created_at": time.time(),
            **more,
        }

    @pytest.mark.asyncio
    async def test_reject_takes_the_request_without_sending(self):
        self.pending()
        with patch("sernia_mcp.tools.approvals.send_sms_core", new=AsyncMock()) as send:
            out = await approvals._confirm_send_sms(pending_id="pid", decision="reject")
        assert "Cancelled" in out
        assert "pid" not in approvals._PENDING
        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unknown_request_raises_and_sends_nothing(self):
        with patch("sernia_mcp.tools.approvals.send_sms_core", new=AsyncMock()) as send:
            with pytest.raises(ToolError, match="unknown or already decided"):
                await approvals._confirm_send_sms(pending_id="nope", decision="approve")
        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_request_of_another_kind_is_left_alone(self):
        self.pending(type="email")
        with pytest.raises(ToolError, match="unknown or already decided"):
            await approvals._confirm_send_sms(pending_id="pid", decision="approve")
        assert "pid" in approvals._PENDING

    @pytest.mark.asyncio
    async def test_approve_sends_exactly_once(self):
        self.pending(to_phone="+15551230002", message="hello", contact_name="Bob")
        fake = SmsResult(
            to_phone="+15551230002",
            contact_name="Bob",
            line_name="Sernia Team",
            parts_sent=1,
            message_chars=5,
        )
        with patch(
            "sernia_mcp.tools.approvals.send_sms_core",
            new=AsyncMock(return_value=fake),
        ) as send:
            out = await approvals._confirm_send_sms(pending_id="pid", decision="approve")
        assert send.await_count == 1
        send.assert_awaited_with("+15551230002", "hello")
        assert "SMS sent to Bob" in out
        assert "pid" not in approvals._PENDING

    @pytest.mark.asyncio
    async def test_an_expired_request_raises_and_sends_nothing(self):
        self.pending(created_at=0.0)
        with patch("sernia_mcp.tools.approvals.send_sms_core", new=AsyncMock()) as send:
            with pytest.raises(ToolError, match="expired"):
                await approvals._confirm_send_sms(pending_id="pid", decision="approve")
        send.assert_not_called()
        assert "pid" not in approvals._PENDING


class TestConfirmSendEmail:
    def pending(self, **more) -> None:
        approvals._PENDING["eid"] = {
            "type": "email",
            "owner": "local",
            "to": ["ok@serniacapital.com"],
            "subject": "ping",
            "body": "b",
            "all_internal": True,
            "created_at": time.time(),
            **more,
        }

    @pytest.mark.asyncio
    async def test_reject_takes_the_request_without_sending(self):
        self.pending()
        with patch("sernia_mcp.tools.approvals.send_email_core", new=AsyncMock()) as send:
            out = await approvals._confirm_send_email(pending_id="eid", decision="reject")
        assert "Cancelled email" in out
        assert "eid" not in approvals._PENDING
        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_approve_sends_exactly_once(self):
        self.pending()
        fake = EmailSendResult(
            to=["ok@serniacapital.com"],
            subject="ping",
            from_address="pat@serniacapital.com",
            message_id="MID123",
        )
        with patch(
            "sernia_mcp.tools.approvals.send_email_core",
            new=AsyncMock(return_value=fake),
        ) as send:
            out = await approvals._confirm_send_email(pending_id="eid", decision="approve")
        assert send.await_count == 1
        assert "MID123" in out

    @pytest.mark.asyncio
    async def test_an_unknown_request_raises(self):
        with pytest.raises(ToolError, match="unknown or already decided"):
            await approvals._confirm_send_email(pending_id="nope", decision="approve")


# ------------------------------------------------------- what an entry tool queues


class TestEntryToolsQueueARequest:
    @pytest.mark.asyncio
    async def test_quo_send_sms(self, card_client, upstream):
        result = await card_client.call_tool(*CARDS["sms"])

        (request,) = approvals._PENDING.values()
        assert request["type"] == "sms"
        assert request["owner"] == "local"  # auth is off in tests
        assert request["to_phone"] == "+15551230000"
        assert request["message"] == "hello"
        assert request["contact_name"] == "Alice"
        assert request["is_internal"] is False
        assert "created_at" in request
        card = result.structured_content
        assert card and "$prefab" in card and "view" in card

    @pytest.mark.asyncio
    async def test_a_group_text(self, card_client, upstream):
        await card_client.call_tool(*CARDS["group"])

        (request,) = approvals._PENDING.values()
        assert request["group"] is True
        assert request["to_phones"] == ["+15551230000", "+15551230001"]
        assert request["contact_name"] == "Alice, Bob"

    @pytest.mark.asyncio
    async def test_google_send_email(self, card_client, upstream):
        result = await card_client.call_tool(*CARDS["email"])

        (request,) = approvals._PENDING.values()
        assert request["type"] == "email"
        assert request["all_internal"] is False
        assert result.structured_content and "$prefab" in result.structured_content


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject", "expired", "different_user"])
async def test_internal_contact_grants_are_exact_and_single_use(
    card_client, upstream, monkeypatch, decision
):
    card = await card_client.call_tool(*CARDS["contact"])
    create = upstream["contact"]
    create.assert_not_awaited()
    shown = json.dumps(card.structured_content)
    assert "Sernia AI by SMS" in shown and "+15551230000" in shown and "+15551230001" in shown
    action = _action(card, "reject" if decision == "reject" else "approve")
    pending = action["arguments"]["pending_id"]
    if decision == "expired":
        approvals._PENDING[pending]["created_at"] -= 601
        with pytest.raises(ToolError, match="expired"):
            await card_client.call_tool(action["tool"], action["arguments"])
    elif decision == "different_user":
        with monkeypatch.context() as patcher:
            patcher.setattr(approvals, "_signed_in_user", lambda: "other")
            with pytest.raises(ToolError, match="another user"):
                await card_client.call_tool(action["tool"], action["arguments"])
        reject = _action(card, "reject")
        await card_client.call_tool(reject["tool"], reject["arguments"])
    else:
        await card_client.call_tool(action["tool"], action["arguments"])
    with pytest.raises(ToolError, match="already decided"):
        await card_client.call_tool(action["tool"], action["arguments"])
    if decision == "approve":
        create.assert_awaited_once()
        args = create.await_args.kwargs
        assert args["approved"] is True and args["company"] == CARDS["contact"][1]["company"]
        assert args["phone_numbers"] == [
            {"value": number, "name": "Phone Number"} for number in ("+15551230000", "+15551230001")
        ]
        assert args["tags"] == ["Test"] and args["role"] == "Staff"
        assert args["custom_fields"] == CARDS["contact"][1]["custom_fields"]
    else:
        create.assert_not_awaited()


@pytest.mark.asyncio
async def test_ordinary_contact_is_created_without_a_card(plain_client, card_client, upstream):
    args = {
        "first_name": "Dana",
        "last_name": "Example",
        "company": "Vendor",
        "custom_fields": [{"key": "a" * 24, "value": None}],
    }
    for client in (plain_client, card_client):
        result = await client.call_tool("quo_create_contact", args)
        assert result.content[0].text == "Contact created"
        assert not approvals._PENDING
        assert upstream["contact"].await_args.kwargs == args


@pytest.mark.parametrize("kind", ["sms", "group"])
@pytest.mark.parametrize("replace", ["line", "membership"])
async def test_approval_cannot_change_the_reviewed_sms_route(
    card_client, upstream, monkeypatch, kind, replace
):
    card = await card_client.call_tool(*CARDS[kind])
    action = _action(card, "approve")
    resolve = (
        approvals.resolve_group_sms_routing_core
        if kind == "group"
        else approvals.resolve_sms_routing_core
    )
    changes = (
        {"from_phone_id": "different-line"}
        if replace == "line"
        else ({"contact_ids": ("new", "second")} if kind == "group" else {"contact_id": "new"})
    )
    clear = []
    monkeypatch.setattr(approvals, "invalidate_contact_cache", lambda: clear.append(True))
    resolve.return_value = resolve.return_value.model_copy(update=changes)
    with pytest.raises(ToolError, match="changed"):
        await card_client.call_tool(action["tool"], action["arguments"])
    with pytest.raises(ToolError, match="already decided"):
        await card_client.call_tool(action["tool"], action["arguments"])
    upstream[kind].assert_not_awaited()
    assert clear == [True]


@pytest.fixture
def internal(upstream):
    """Verified internal destinations. Only the directory and domain confer that status."""
    for kind, resolve, field in (
        ("sms", approvals.resolve_sms_routing_core, "is_internal"),
        ("group", approvals.resolve_group_sms_routing_core, "all_internal"),
    ):
        resolve.return_value = resolve.return_value.model_copy(
            update={field: True, "from_phone_id": "internal", "line_name": "Sernia AI"}
        )
        upstream[kind].return_value = SMS_SENT.model_copy(update={"line_name": "Sernia AI"})
    to = ["team+ops@serniacapital.com", "staff@SERNIAcapital.com"]
    upstream["email"].return_value = EMAIL_SENT.model_copy(update={"to": to})
    return {
        "sms": CARDS["sms"],
        "group": CARDS["group"],
        "email": ("google_send_email", {"to": to, "subject": "s", "body": "b"}),
    }


@pytest.mark.parametrize("kind", ["sms", "group", "email"])
async def test_internal_without_ui_sends_once_on_the_verified_route(
    plain_client, upstream, internal, kind
):
    tool, args = internal[kind]
    result = await plain_client.call_tool(tool, args)
    assert "sent to" in result.content[0].text
    assert not list(_buttons(result.structured_content))
    assert not approvals._PENDING
    if kind == "email":
        upstream[kind].assert_awaited_once_with(
            **args, user_email=approvals.resolve_user_email_for_request()
        )
    else:
        resolve = (
            approvals.resolve_group_sms_routing_core
            if kind == "group"
            else approvals.resolve_sms_routing_core
        )
        resolve.assert_awaited_once_with(args["to_phone"])
        upstream[kind].assert_awaited_once_with(
            args["to_phone"], args["message"], routing=resolve.return_value
        )


@pytest.mark.parametrize("kind", ["sms", "group", "email"])
async def test_internal_card_client_still_needs_identity_but_no_storage(
    card_client, upstream, internal, monkeypatch, kind
):
    storage = AsyncMock()
    monkeypatch.setattr(approvals.persistence, "approval_store", storage)
    token = SimpleNamespace(claims={"email": "owner@serniacapital.com"})
    monkeypatch.setattr(approvals, "get_access_token", lambda: token)
    with pytest.raises(ToolError, match="Sign in"):
        await card_client.call_tool(*internal[kind])
    upstream[kind].assert_not_awaited()

    token.claims["sub"] = "user_1"
    result = await card_client.call_tool(*internal[kind])
    assert "sent to" in result.content[0].text
    assert not list(_buttons(result.structured_content))
    upstream[kind].assert_awaited_once()
    storage.put.assert_not_awaited()
    assert not approvals._PENDING


async def test_direct_send_reports_partial_delivery_without_retry(card_client, upstream, internal):
    upstream["sms"].side_effect = ExternalServiceError("failed on part 2")
    with pytest.raises(ToolError, match="Read the thread before sending again"):
        await card_client.call_tool(
            "quo_send_sms", {"to_phone": "+15551230000", "message": "a" * 600}
        )
    upstream["sms"].assert_awaited_once()
    assert not approvals._PENDING


async def test_direct_email_missing_receipt_does_not_retry_or_queue(
    card_client, upstream, internal
):
    sent = upstream["email"]
    sent.return_value = sent.return_value.model_copy(update={"message_id": None})
    with pytest.raises(ToolError, match="Check Sent before sending again"):
        await card_client.call_tool(*internal["email"])
    sent.assert_awaited_once()
    assert not approvals._PENDING


async def test_mixed_email_keeps_the_whole_message_on_one_card(card_client, upstream):
    to = ["staff@serniacapital.com", "outside@example.test"]
    await card_client.call_tool("google_send_email", {"to": to, "subject": "hello", "body": "test"})
    (pending,) = approvals._PENDING.values()
    assert pending["to"] == to and not pending["all_internal"]
    upstream["email"].assert_not_awaited()


@pytest.mark.parametrize(
    ("to", "subject"),
    [
        ([], "empty"),
        (["outside@example.test,staff@serniacapital.com"], "joined recipients"),
        (["staff@serniacapital.com\r\nBcc: outside@example.test"], "malformed"),
        (["staff@serniacapital.com"], "hello\nBcc: outside@example.test"),
    ],
)
async def test_invalid_email_headers_never_send_or_queue(card_client, upstream, to, subject):
    with pytest.raises(ToolError, match=r"email address|empty|single line"):
        await card_client.call_tool(
            "google_send_email", {"to": to, "subject": subject, "body": "test"}
        )
    upstream["email"].assert_not_awaited()
    assert not approvals._PENDING


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_playbook_publication_binds_the_exact_preview(card_client, upstream, decision):
    card = await card_client.call_tool(*CARDS["playbook"])
    preview = upstream["preview"].return_value
    assert card.structured_content["state"]["review"] == preview
    action = _action(card, decision)
    assert set(action["arguments"]) == {"pending_id", "decision"}
    upstream["playbook"].assert_not_awaited()
    await card_client.call_tool(action["tool"], action["arguments"])
    if decision == "approve":
        upstream["playbook"].assert_awaited_once_with("oat_test", "owner", "c" * 32, preview)
    else:
        upstream["playbook"].assert_not_awaited()
    with pytest.raises(ToolError, match="already decided"):
        await card_client.call_tool(action["tool"], action["arguments"])


@pytest.mark.asyncio
async def test_long_playbook_and_unavailable_admin_never_queue(card_client, upstream):
    upstream["preview"].return_value = "x" * 32001
    with pytest.raises(ToolError, match="long draft"):
        await card_client.call_tool(*CARDS["playbook"])
    upstream["preview"].side_effect = ExternalServiceError("Requires administrator.")
    with pytest.raises(ToolError, match="administrator"):
        await card_client.call_tool(*CARDS["playbook"])
    assert approvals._PENDING == {}
    upstream["playbook"].assert_not_awaited()
