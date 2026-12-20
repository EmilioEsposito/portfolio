"""Exercise the embedded transport against the worktree database and synthetic providers."""

import dataclasses
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock

import pytest
from sernia_mcp.core import rental_listings as listings
from sernia_mcp.core import showing_bookings as showings
from sernia_mcp.core.errors import ExternalServiceError

from api.src.rental_listings import zillow_ad
from api.src.rental_listings.schema import ShowingRules
from api.src.sernia_mcp_host.operations import install_operations
from api.src.showing_bookings import routes
from api.src.tests import test_rental_listings as rental_tests
from api.src.tests import test_showing_mcp_routes as http_tests
from api.src.tests.showing_public import UNIT, WEDNESDAY, rows
from api.src.tests.test_rental_listings import LISTING
from api.src.tests.test_showing_mcp_routes import PAT, casey, person, stale_once

# Reuse the same mocked Clerk client, recording text sender, and in-memory calendar
# that exercise the standalone HTTP handlers.
clerk = http_tests.clerk
world = http_tests.world
session = rental_tests.session
TOKEN = "oat_fixture"
pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def embedded(monkeypatch, clerk):
    clerk.users.get_async.return_value.first_name = "Pat"
    clerk.users.get_async.return_value.last_name = "Example"
    for core in (listings, showings):
        monkeypatch.setattr(core, "_request", AsyncMock(side_effect=AssertionError("HTTP call")))
    restore = install_operations()
    try:
        yield
    finally:
        restore()


@pytest.mark.parametrize("reason", ["other_client", "session", "missing_client", "unverified"])
async def test_every_operation_requires_the_correct_oauth_user(reason, clerk, monkeypatch):
    token = TOKEN
    if reason == "other_client":
        clerk.oauth.payload["client_id"] = "other"
    elif reason == "session":
        token = "eyJhbGciOi.session.jwt"
    elif reason == "missing_client":
        monkeypatch.delenv(http_tests.mcp_routes.MCP_CLIENT_ID_ENV)
    else:
        clerk.users.get_async.return_value = person(status="unverified")

    for call in (
        lambda: listings.read_rental_data(token),
        lambda: listings.read_zillow_ad(token, UNIT),
        lambda: listings.read_history(token, UNIT, 5),
        lambda: listings.save_listing(token, listings.ListingPlan({}, None, [])),
        lambda: listings.save_rules(token, listings.RulesPlan({}, {}, [])),
        lambda: showings.read_showings(token),
        lambda: showings.preview_booking(token, {}),
        lambda: showings.book(token, {}, "approved"),
        lambda: showings.preview_cancellation(token, 1, None),
        lambda: showings.cancel(token, 1, None, "approved"),
    ):
        with pytest.raises(ExternalServiceError, match="HTTP 401"):
            await call()
    if reason in {"other_client", "unverified"}:
        assert clerk.seen == [["oauth_token"]] * 10


async def test_listing_round_trip_validates_and_keeps_audit_and_optimistic_locking(session, clerk):
    unverified = person("alias@serniacapital.com", status="unverified")
    clerk.users.get_async.return_value.email_addresses[:0] = unverified.email_addresses
    initial = LISTING.model_dump(mode="json")
    assert await listings.save_listing(TOKEN, listings.ListingPlan(initial, None, [])) == initial
    data = await listings.read_rental_data(TOKEN)
    assert data == {"listings": [initial], "showing_rules": ShowingRules().model_dump(mode="json")}

    with pytest.raises(listings.RefusedError, match="access code"):
        await listings.save_listing(
            TOKEN,
            listings.plan_listing_change(
                data, unit=LISTING.unit, add_internal_notes=["Door code 1234"]
            ),
        )
    changed = listings.plan_listing_change(data, unit=LISTING.unit, asking_rent=1600)
    saved = await listings.save_listing(TOKEN, changed)
    assert saved["asking_rent"] == 1600
    with pytest.raises(listings.RefusedError, match="Someone changed"):
        await listings.save_listing(TOKEN, changed)
    rules = listings.plan_rules_change(data, add_blackout_dates=[date(2027, 6, 1)])
    assert await listings.save_rules(TOKEN, rules) == rules.rules
    with pytest.raises(listings.RefusedError, match="Someone changed"):
        await listings.save_rules(TOKEN, rules)

    changes = await listings.read_history(TOKEN, None, 10)
    assert [item["subject"] for item in changes] == ["showing_rules", LISTING.unit, LISTING.unit]
    assert {item["changed_by"] for item in changes} == {f"Pat Example <{PAT}>"}
    assert {item["source"] for item in changes} == {"Sernia MCP"}
    assert (await listings.read_history(TOKEN, LISTING.unit, 1))[0]["snapshot"] == saved
    with pytest.raises(ExternalServiceError, match="422"):
        await listings.read_history(TOKEN, None, 201)


async def test_zillow_read_keeps_the_unit_name_and_error_mapping(session, monkeypatch):
    listing = LISTING.model_copy(update={"unit": "12/14"})
    await listings.save_listing(
        TOKEN, listings.ListingPlan(listing.model_dump(mode="json"), None, [])
    )
    ad = zillow_ad.ZillowAd(
        url="https://example.com/ad", fetched_at=datetime.now(UTC), title="12/14", page_text="Test"
    )
    fetch = AsyncMock(return_value=ad)
    monkeypatch.setattr(zillow_ad, "read_ad", fetch)
    assert await listings.read_zillow_ad(TOKEN, " 12/14 ") == ad.model_dump(mode="json")
    fetch.assert_awaited_once_with(listing)
    fetch.side_effect = zillow_ad.ZillowAdUnavailable("fixture error")
    with pytest.raises(ExternalServiceError, match="Could not read the Zillow ad.*fixture error"):
        await listings.read_zillow_ad(TOKEN, "12/14")


@pytest.fixture
def http_app(world):
    # Bind the HTTP overrides before replacing the direct clock and sender.
    return http_tests.mcp_app(world)


@pytest.fixture
def booking_world(world, monkeypatch, http_app):
    monkeypatch.setattr(routes, "clock", lambda: world.now)
    monkeypatch.setattr(routes, "text_sender", lambda: world.texts)
    return world


async def test_preview_and_decision_use_the_same_checks_as_the_http_routes(http_app, booking_world):
    async with booking_world.client(http_app) as client:
        remote = await client.get(f"{http_tests.MCP}/showings", params={"unit": UNIT})
        assert remote.json() == await showings.read_showings(TOKEN, f" {UNIT} ")
        preview = await client.post(f"{http_tests.MCP}/showings/bookings/preview", json=casey())
    effect = await showings.preview_booking(TOKEN, casey())
    assert effect == preview.json()["effect"]
    assert (await rows())[1] == [] and booking_world.texts.sent == []

    booked = await showings.book(TOKEN, casey(), effect)
    assert booked.startswith(f"Booked Casey Morgan at {UNIT}")
    (showing,), (attendee,), _ = await rows()
    assert attendee.texts_consent_page == f"team:{PAT} (via Sernia MCP)"
    sentence = await showings.preview_cancellation(TOKEN, showing.id, None)
    with pytest.raises(showings.EffectChangedError) as refused:
        await showings.cancel(TOKEN, showing.id, None, "stale")
    assert refused.value.effect == sentence
    assert (await rows())[0][0].status == "scheduled"
    result = await showings.cancel(TOKEN, showing.id, None, sentence)
    assert result.startswith("Cancelled.") and (await rows())[0][0].status == "cancelled"


async def test_booking_checks_types_and_rechecks_the_effect_under_lock(booking_world, monkeypatch):
    with pytest.raises(showings.RefusedError, match="texts_accepted"):
        await showings.preview_booking(TOKEN, casey(texts_accepted="yes"))
    stale_once(
        monkeypatch, "preview_booking", lambda real: dataclasses.replace(real, sentence="old")
    )
    with pytest.raises(showings.EffectChangedError) as refused:
        await showings.book(TOKEN, casey(), "old")
    assert "Books Casey Morgan" in refused.value.effect
    assert (await rows())[1] == [] and booking_world.texts.sent == []


async def test_off_market_date_cannot_cancel_showings_from_the_mcp(booking_world):
    listing = booking_world.listing.model_dump(mode="json")
    await listings.save_listing(TOKEN, listings.ListingPlan(listing, None, []))
    await http_tests.page_book(booking_world)
    sent = len(booking_world.texts.sent)
    data = await listings.read_rental_data(TOKEN)
    plan = listings.plan_listing_change(data, unit=UNIT, off_market_on=WEDNESDAY)
    with pytest.raises(listings.RefusedError, match="This tool cannot confirm"):
        await listings.save_listing(TOKEN, plan)
    assert (await rows())[0][0].status == "scheduled"
    assert len(booking_world.texts.sent) == sent
    assert len(await listings.read_history(TOKEN, UNIT, 10)) == 1


async def test_unexpected_failures_do_not_reach_the_model(clerk):
    clerk.users.get_async.side_effect = RuntimeError("private upstream details")
    with pytest.raises(ExternalServiceError, match="could not complete") as refused:
        await showings.read_showings(TOKEN)
    assert "private" not in str(refused.value)
