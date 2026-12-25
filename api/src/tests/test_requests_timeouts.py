"""Direct provider requests have timeouts and surface failed certificate checks."""

import json
import ssl
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import requests
from sernia_mcp.clients import tls

from api.src.clickup.service import get_peppino_view_tasks
from api.src.contact.models import Contact
from api.src.contact.service import ContactCreate
from api.src.open_phone import routes, service

PERSON = {
    "slug": "test-timeout",
    "phone_number": "+14125550123",
    "first_name": "Test",
    "last_name": "Person",
    "email": "test@example.com",
    "company": "Test",
    "role": "Test",
}
SHEET_ROW = {
    "external_id": "e4125550123",
    "Lease Start Date": "2026-01-01",
    "Lease End Date": "2026-12-31",
    "Company": "Test",
    "Email": "test@example.com",
    "First Name": "Test",
    "Last Name": "Person",
    "Phone Number": "+14125550123",
    "Role": "Test",
}
NONE_FOUND = {"data": []}
ONE_FOUND = {"data": [{"id": "contact-1"}]}


@pytest.fixture
def db(monkeypatch):
    session = AsyncMock()
    found = MagicMock()
    found.scalars.return_value.first.return_value = Contact(**PERSON)
    session.execute.return_value = found
    session.merge.side_effect = lambda contact: contact
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    factory.return_value.__aexit__.return_value = False
    monkeypatch.setattr(service, "AsyncSessionFactory", factory)
    return session


async def upsert():
    await service.upsert_openphone_contact(ContactCreate(**PERSON))


async def look_up():
    await service.get_contacts_by_external_ids(["e4125550123"])


async def create_all():
    await routes.create_contacts_in_openphone(overwrite=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [requests.exceptions.ReadTimeout, requests.exceptions.SSLError])
@pytest.mark.parametrize(
    "call, answers, methods",
    [
        pytest.param(get_peppino_view_tasks, [], ["GET"], id="clickup-view"),
        pytest.param(upsert, [], ["GET"], id="upsert-lookup"),
        pytest.param(upsert, [ONE_FOUND], ["GET", "PATCH"], id="upsert-patch"),
        pytest.param(upsert, [NONE_FOUND], ["GET", "POST"], id="upsert-post"),
        pytest.param(look_up, [], ["GET"], id="contacts-by-external-id"),
        pytest.param(create_all, [], ["GET"], id="create-custom-fields"),
        pytest.param(
            create_all, [NONE_FOUND, ONE_FOUND], ["GET", "GET", "DELETE"], id="create-delete"
        ),
        pytest.param(
            create_all, [NONE_FOUND, NONE_FOUND], ["GET", "GET", "POST"], id="create-post"
        ),
    ],
)
async def test_provider_failure_ends_the_call_once(
    monkeypatch, db, call, answers, methods, failure
):
    """The first calls get ``answers``; the one after them fails."""
    sent = []
    alert = Mock()
    monkeypatch.setattr(tls, "_next_alert", {})
    monkeypatch.setattr(tls.logfire, "error", alert)

    def send(self, request, timeout=None, **kwargs):
        sent.append(request.method)
        assert timeout is not None, f"{request.method} {request.url} would wait forever"
        if len(sent) > len(answers):
            if failure is requests.exceptions.SSLError:
                raise failure(ssl.SSLCertVerificationError("private"), request=request)
            raise failure("synthetic", request=request)
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response._content = json.dumps(answers[len(sent) - 1]).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setenv("QUO_API_KEY_PORTFOLIO", "synthetic")
    monkeypatch.setattr(routes, "get_contacts_sheet_as_json", lambda: [dict(SHEET_ROW)] * 36)
    monkeypatch.setattr(routes.time, "sleep", lambda seconds: None)

    with pytest.raises(failure):
        await call()

    # The call may have taken effect at the provider, so it is not sent again.
    assert sent == methods
    db.commit.assert_not_awaited()
    if failure is requests.exceptions.SSLError:
        alert.assert_called_once_with(
            "Outbound TLS certificate verification failed",
            provider="clickup" if call is get_peppino_view_tasks else "quo",
            failure_category="certificate_verification",
        )
