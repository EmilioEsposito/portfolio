"""HTTP upload limits on the deployed app, without provider traffic."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from sernia_mcp.request_limits import RequestBodyLimit
from starlette.responses import Response

from api import index
from api.src.agent_conversations import auth
from api.src.utils import chat_attachments

pytestmark = pytest.mark.asyncio


def _client(app=index.app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.parametrize(
    "path",
    [
        "/api/open_phone/send_message",
        "/api/user/webhook/clerk",
        "/api/agent-conversations/conversation/1/approve",
        "/api/sernia-ai/conversation/1/approve",
    ],
)
@pytest.mark.parametrize("length,expected_reads", [("5", 0), (None, 2), ("2", 2)])
async def test_limit_precedes_parsing_and_auth(monkeypatch, path, length, expected_reads):
    monkeypatch.setattr(index, "DEFAULT_BODY_BYTES", 4)
    reads = []

    async def chunks():
        for chunk in (b"1234", b"5", b"6"):
            reads.append(chunk)
            yield chunk

    headers = {"content-length": length} if length else {}
    async with _client() as client:
        response = await client.post(path, headers=headers, content=chunks())
    assert response.status_code == 413
    assert len(reads) == expected_reads


@pytest.mark.parametrize(
    "action",
    [
        "units/12-A/bookings",
        "units/12-A/lead-booking",
        "units/12-A/lead-booking/unit",
        "units/12-A/lead-booking/details",
        "bookings/lookup",
        "bookings/mobile",
        "bookings/cancel",
        "team-phone",
    ],
)
async def test_public_form_cap_also_applies_before_the_booking_switch(action):
    async def chunks():
        yield b" " * (32 * 1024)
        yield b"x"
        pytest.fail("The form kept reading after the limit")

    path = "/api/showing-bookings/public/" + action
    async with _client() as client:
        assert (await client.post(path, content=chunks())).status_code == 413
        assert (await client.post(path, headers={"Content-Length": "32769"})).status_code == 413


async def test_chat_auth_precedes_upload_and_owns_the_larger_limit(monkeypatch):
    monkeypatch.setattr(index, "DEFAULT_BODY_BYTES", 1)
    monkeypatch.setattr(chat_attachments, "MAX_REQUEST_BYTES", 4)
    denied = AsyncMock(side_effect=HTTPException(401))
    monkeypatch.setattr(auth, "verify_serniacapital_user", denied)

    async def unread():
        pytest.fail("Chat upload was read before authentication")
        yield b"x"

    async with _client() as client:
        path = "/api/sernia-ai/chat"
        assert (await client.post(path, content=unread())).status_code == 401
        denied.assert_awaited_once()
        monkeypatch.setattr(
            auth, "verify_serniacapital_user", AsyncMock(return_value=SimpleNamespace())
        )
        # {} passes the larger byte limit but fails the chat schema.
        assert (await client.post(path, content=b"{}")).status_code == 400
        assert (await client.post(path, content=b"12345")).status_code == 413


@pytest.mark.parametrize("stall", [True, False])
async def test_upload_deadline_includes_chunks_that_return_immediately(stall):
    async def unreachable(scope, receive, send):
        pytest.fail("An incomplete upload reached the application")

    async def chunks():
        if stall:
            await asyncio.Event().wait()
        yield b"x"

    async with _client(RequestBodyLimit(unreachable, timeout=0.01 if stall else 0)) as client:
        assert (await client.post("/", content=chunks())).status_code == 408


async def test_handler_duration_is_independent_of_upload_deadline():
    async def slow_response(scope, receive, send):
        assert (await receive())["body"] == b"{}"
        await asyncio.sleep(0.03)
        await Response(status_code=204)(scope, receive, send)

    async with _client(RequestBodyLimit(slow_response, timeout=0.02)) as client:
        assert (await client.post("/", content=b"{}")).status_code == 204
