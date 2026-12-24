"""The daily ClickUp job must leave the event loop free while it waits for ClickUp."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import requests

from api.src.clickup import service


@pytest.mark.asyncio
async def test_event_loop_runs_while_clickup_is_slow(monkeypatch):
    task = {
        "name": "Synthetic task",
        "due_date": "1767268800000",
        "status": {"status": "to do"},
        "list": {"id": "1"},
        "priority": None,
        "url": "https://example.com/task",
    }
    request_started = threading.Event()
    loop_ran = threading.Event()
    answered_while_loop_ran = []

    def send(self, request, **kwargs):
        request_started.set()
        # ClickUp answers once other work has run on the loop, or gives up after 2 seconds.
        answered_while_loop_ran.append(loop_ran.wait(timeout=2))
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response._content = json.dumps({"tasks": [task]}).encode()
        return response

    async def other_work():
        while not request_started.is_set():
            await asyncio.sleep(0.01)
        loop_ran.set()

    get_contact = AsyncMock(return_value=SimpleNamespace(phone_number="+14125550123"))
    send_message = AsyncMock()
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setattr(service, "get_contact_by_slug", get_contact)
    monkeypatch.setattr(service, "send_message", send_message)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")

    await asyncio.gather(service.get_peppino_view_tasks(), other_work())

    assert answered_while_loop_ran == [True]
    get_contact.assert_awaited_once_with("peppino")
    send_message.assert_awaited_once_with(
        message=(
            "Sernia Task Reminder - Reply with updates"
            "\n-------------\nTask: Synthetic task\nDue: 2026-01-01"
        ),
        to_phone_number="+14125550123",
        from_phone_number=service.QUO_SERNIA_AI_PHONE_ID,
    )
