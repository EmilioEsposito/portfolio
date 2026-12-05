"""Signature verification rejects unsigned/malformed OpenPhone webhooks with 403."""

import base64
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from api.index import app
from api.src.database.database import get_session
from api.src.open_phone import routes
from api.src.open_phone.routes import verify_open_phone_signature

SECRET = base64.b64encode(b"test-signing-key").decode()


def _request(headers: dict[str, str], body: bytes = b"{}") -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/open_phone/webhook",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("QUO_WEBHOOK_SECRET", SECRET)


@pytest.mark.asyncio
async def test_missing_signature_header_is_403():
    with pytest.raises(HTTPException) as exc:
        await verify_open_phone_signature(_request({}))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_malformed_signature_header_is_403():
    with pytest.raises(HTTPException) as exc:
        await verify_open_phone_signature(_request({"openphone-signature": "garbage"}))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_valid_signature_passes():
    body = b'{"id": "evt"}'
    header = _signature(body)
    assert (
        await verify_open_phone_signature(_request({"openphone-signature": header}, body)) is True
    )


def _signature(body: bytes) -> str:
    ts = "1700000000000"
    digest = base64.b64encode(
        hmac.new(base64.b64decode(SECRET), ts.encode() + b"." + body, "sha256").digest()
    ).decode()
    return f"hmac;1;{ts};{digest}"


@pytest.mark.asyncio
async def test_bad_digest_is_403():
    header = "hmac;1;1700000000000;" + base64.b64encode(b"nope").decode()
    with pytest.raises(HTTPException) as exc:
        await verify_open_phone_signature(_request({"openphone-signature": header}))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("length, expected_reads", [("17", 0), (None, 2), ("1", 2)])
async def test_oversize_rejected_before_body_parsing(monkeypatch, length, expected_reads):
    monkeypatch.setattr(routes, "MAX_WEBHOOK_BYTES", 16)
    reads = []

    async def chunks():
        for chunk in (b" " * 16, b" ", b"{}"):
            reads.append(chunk)
            yield chunk

    headers = {"content-type": "application/json"}
    if length is not None:
        headers["content-length"] = length
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/api/open_phone/webhook", headers=headers, content=chunks())
    assert response.status_code == 413
    assert len(reads) == expected_reads


@pytest.mark.asyncio
@pytest.mark.parametrize("valid_signature", [True, False])
async def test_event_at_limit_requires_valid_signature(monkeypatch, valid_signature):
    body = json.dumps(
        {
            "id": "evt-test",
            "object": "event",
            "type": "call.summary.completed",
            "createdAt": "2026-01-01T00:00:00Z",
            "apiVersion": "v3",
            "data": {
                "object": {
                    "object": "callSummary",
                    "status": "completed",
                    "callId": "call-test",
                    "summary": ["Follow up"],
                    "nextSteps": [],
                }
            },
        },
        indent=2,
    ).encode()
    monkeypatch.setattr(routes, "MAX_WEBHOOK_BYTES", len(body))
    session = AsyncMock()
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=1))
    monkeypatch.setitem(app.dependency_overrides, get_session, lambda: session)
    monkeypatch.setattr(
        routes, "get_contact_by_slug", AsyncMock(return_value=SimpleNamespace(phone_number="test"))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/open_phone/webhook",
            content=body,
            headers={
                "content-type": "application/json",
                "openphone-signature": _signature(body if valid_signature else b"{}"),
            },
        )
    if not valid_signature:
        assert response.status_code == 403
        session.execute.assert_not_awaited()
        return
    assert response.status_code == 200, response.text
    assert response.json() == {"message": "Event recorded successfully"}
    session.commit.assert_awaited_once()


def test_webhook_rejects_other_methods_before_body_checks(client):
    response = client.get(
        "/api/open_phone/webhook", headers={"content-length": str(routes.MAX_WEBHOOK_BYTES + 1)}
    )
    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
