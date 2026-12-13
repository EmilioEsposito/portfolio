"""Shared visits in an isolated Postgres, with stand-ins for every provider."""

import asyncio
from datetime import timedelta

import pytest
import pytest_asyncio

from api.src.database.database import AsyncSessionFactory
from api.src.rental_listings import service
from api.src.rental_listings.schema import RelatedUnit, RentalListing, ResidentPolicy, ShowingRules
from api.src.showing_bookings import (
    bookings,
    cancelling,
    host_event,
    itinerary,
    open_times,
    residents,
    team_actions,
)
from api.src.tests.showing_helpers import clear_showing_data
from api.src.tests.showing_public import (
    NOW,
    UNIT,
    PublicWorld,
    add_world_rows,
    at,
    booking,
    install,
    rows,
)
from api.src.tests.test_rental_listings import clear_rental_data

B, C, D = "324-01", "324-02", "900-03"


@pytest_asyncio.fixture
async def world(monkeypatch):
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    open_times.forget_free_busy()
    await clear_showing_data()
    await clear_rental_data()
    w = PublicWorld()
    # Keep the actual listing store, including reciprocal saves.
    read = service.read_listings
    install(w, monkeypatch)
    monkeypatch.setattr(service, "read_listings", read)
    monkeypatch.setattr(cancelling, "clock", lambda: NOW)
    await add_world_rows(w)
    w.listing.show_with = {B: RelatedUnit(mode="auto"), C: RelatedUnit(mode="offer")}
    async with AsyncSessionFactory() as db:
        for idx, unit in enumerate((B, C, D, UNIT)):
            w.residents.add("Resident", f"+1412555014{idx}", unit=unit)
            listing = (
                w.listing
                if unit == UNIT
                else RentalListing(unit=unit, address=f"{unit[:3]} Example St Apt {unit[-2:]}")
            )
            await service.save_listing(db, listing, changed_by="test")
    yield w
    await clear_showing_data()
    await clear_rental_data()
    open_times.forget_free_busy()


async def reserve(unit=UNIT, name="Alex", extras=(), now=NOW):
    return await team_actions.book_for_caller(
        team_actions.TeamBookingRequest(
            unit=unit, start=at(16).isoformat(), name=name, additional_units=list(extras)
        ),
        taken_by="test",
        now=now,
    )


async def change(unit, **changes):
    async with AsyncSessionFactory() as db:
        item = await service.read_listing(db, unit)
        await service.save_listing(db, item.model_copy(update=changes), changed_by="test")


@pytest.mark.asyncio
async def test_two_concurrent_front_doors_reserve_one_host_and_notify_once(world):
    a, b = await asyncio.gather(reserve(), reserve(B, "Robin"))
    assert a.showing_id == b.showing_id
    visits, people, notices = await rows()
    assert len(visits) == 1 and len(people) == 2
    assert {tuple(p.requested_units) for p in people} == {(UNIT,), (B,)}
    assert sorted(
        n.resident_unit for n in notices if n.kind == residents.NEW_SHOWING_KIND
    ) == sorted([UNIT, B])
    assert not (await open_times.recheck(D, at(16), now=NOW)).ok
    assert not (await open_times.recheck(C, at(16), now=NOW)).ok
    await reserve(UNIT, "Third", extras=[B])
    check = await open_times.recheck(B, at(16), now=NOW)
    assert check.places_left == 1
    outcomes = await asyncio.gather(
        reserve(B, "Fourth"), reserve(UNIT, "Fifth"), return_exceptions=True
    )
    assert sum(isinstance(result, bookings.Refused) for result in outcomes) == 1
    assert (await open_times.recheck(B, at(16), now=NOW)).refusal == "full"


@pytest.mark.asyncio
async def test_linked_offer_only_on_acceptance_and_separate_recipient_lifecycle(world):
    assert (await open_times.offers_for_unit(UNIT, now=NOW)).offers[0].also_available
    a = await reserve()
    visits, _, notices = await rows()
    assert C not in visits[0].itinerary
    assert {n.resident_unit for n in notices if n.resident_unit} == {UNIT, B}
    await reserve(UNIT, "Two", extras=[C])
    await world.send_pending()
    visits, people, notices = await rows()
    assert len(people) == 2
    assert set(people[-1].requested_units) == {UNIT, C}
    assert {
        n.recipient
        for n in notices
        if n.kind == residents.NEW_SHOWING_KIND and n.status == "captured"
    } == {"+14125550140", "+14125550141", "+14125550143"}
    async with AsyncSessionFactory() as db:
        event = await host_event.render(db, visits[0], calendar_id="test")
        assert "Optional" in event.description and B in event.description
        assert C in event.description and event.location == world.listing.address
    await world.send_pending(at(9))
    assert {n.resident_unit for n in (await rows())[2] if n.kind == "resident_reminder"} == {
        UNIT,
        B,
        C,
    }
    await cancelling.cancel_showing(a.showing_id, now=at(10))
    assert {n.resident_unit for n in (await rows())[2] if n.kind == residents.CANCELLED_KIND} == {
        UNIT,
        B,
        C,
    }


@pytest.mark.asyncio
async def test_fixed_meeting_after_anchor_off_market_and_public_join(world):
    a = await reserve()
    async with world.client() as client:
        page = (await client.get(f"/api/showing-bookings/public/units/{B}")).json()
        join = next(o for o in page["offers"] if o["join"])
        assert join["meeting"] == world.listing.address
        answer = await client.post(
            f"/api/showing-bookings/public/units/{B}/bookings",
            json=booking(meeting=join["meeting"]),
        )
        assert answer.status_code == 201, answer.text
        assert answer.json()["booking"]["unit"] == B
    await change(UNIT, off_market_on=NOW.date())
    visits, people, _ = await rows()
    assert visits[0].status == "scheduled" and list(visits[0].itinerary) == [B]
    assert visits[0].meeting == world.listing.address
    assert [person.requested_units for person in people if person.status == "booked"] == [[B]]
    assert (await open_times.recheck(B, at(16), now=NOW)).showing_id == a.showing_id
    async with AsyncSessionFactory() as db:
        assert UNIT not in (await service.read_listing(db, B)).show_with


@pytest.mark.asyncio
async def test_ad_hoc_deadline_vacancy_and_suggested_cannot_be_smuggled(world):
    a = await reserve()
    with pytest.raises(bookings.Refused):
        await reserve(UNIT, "Extra", extras=[D])
    with pytest.raises(bookings.Refused):
        await itinerary.change_unit(a.showing_id, C, now=at(15))
    await change(C, resident_policy=ResidentPolicy(mode="vacant"))
    await itinerary.change_unit(a.showing_id, C, now=at(15))
    visits, _, notices = await rows()
    assert visits[0].itinerary[C]["policy"] == "vacant"
    assert not any(n.resident_unit == C for n in notices)
    with pytest.raises(bookings.Refused):
        await itinerary.change_unit(a.showing_id, UNIT, now=at(15), action="remove")
    assert not (await open_times.recheck(D, at(13), now=at(12))).ok


@pytest.mark.asyncio
async def test_pause_uses_local_visit_date_and_expires_without_job(world):
    today = NOW.date()
    pause = ResidentPolicy(mode="paused", start=today, end=today)
    await change(B, resident_policy=pause)
    await change(
        UNIT, resident_policy=ResidentPolicy(mode="paused", start=today, end=at(16).date())
    )
    await reserve()
    assert [n.resident_unit for n in (await rows())[2] if n.resident_unit] == [B]


def test_expanded_evening_window_cannot_outrun_daytime_notice():
    rules = ShowingRules(latest_start=at(23).time())
    now = at(21, 30) - timedelta(days=1)
    assert (
        open_times.start_problem(at(22), RentalListing(unit=UNIT), rules, now)[0] == "inside_notice"
    )
    assert open_times.start_problem(at(22), RentalListing(unit=UNIT), rules, now, join=True) is None


@pytest.mark.asyncio
async def test_public_opt_in_binds_price_and_meeting_and_never_exposes_notice_policy(world):
    async with world.client() as client:
        url = f"/api/showing-bookings/public/units/{UNIT}"
        page = await client.get(url)
        assert "resident_policy" not in page.text and "vacant" not in page.text
        choice = next(o for o in page.json()["offers"] if o["start"] == at(16).isoformat())
        option = next(item for item in choice["also_show"] if item["unit"] == C)
        body = booking(meeting=choice["meeting"], also_show={C: option["version"]})
        await change(C, asking_rent=1775)
        refused = await client.post(url + "/bookings", json=body)
        assert refused.status_code == 409 and await rows() == ([], [], [])
        await change(C, asking_rent=None)
        stale = await client.post(url + "/bookings", json={**body, "meeting": "Other building"})
        assert stale.status_code == 409 and await rows() == ([], [], [])
        response = await client.post(url + "/bookings", json=body)
        assert response.status_code == 201, response.text
        assert response.json()["booking"]["requested_units"] == [UNIT, C]
    visits, parties, notices = await rows()
    assert len(visits) == len(parties) == 1
    assert parties[0].requirement_confirmations[-1]["wording"] == option["label"]
    assert {n.resident_unit for n in notices if n.resident_unit} == {UNIT, B, C}
    assert all("900-03" not in str(n.payload) for n in notices)


@pytest.mark.asyncio
async def test_team_add_requires_approval_and_guard_rechecks_policy(world, monkeypatch):
    from pydantic_ai import ApprovalRequired

    from api.src.sernia_ai.tools import showing_tools as tools
    from api.src.tests.test_showing_tools import ctx, effect_in

    monkeypatch.setattr(tools, "clock", lambda: NOW)
    first = await reserve()
    effect = effect_in(await tools.showing_add_unit(ctx(), first.showing_id, C))
    with pytest.raises(ApprovalRequired):
        await tools.showing_add_unit(ctx(), first.showing_id, C, effect)
    await change(C, resident_policy=ResidentPolicy(mode="vacant"))
    result = await tools.showing_add_unit(ctx(True), first.showing_id, C, effect)
    assert result.startswith("Not added") and C not in (await rows())[0][0].itinerary
    updated = effect_in(await tools.showing_add_unit(ctx(), first.showing_id, C))
    await tools.showing_add_unit(ctx(True), first.showing_id, C, updated)
    assert C in (await rows())[0][0].itinerary


@pytest.mark.asyncio
async def test_lookup_failure_alerts_once_per_unit_and_team_resolution(world, monkeypatch):
    from unittest.mock import AsyncMock

    from api.src.showing_bookings import alerts, outbox
    from api.src.showing_bookings.fakes import RecordingAlerter

    world.residents.fail()
    push = RecordingAlerter()
    sms = AsyncMock()
    monkeypatch.setattr(outbox, "resident_alert_sms", sms)
    visit = await reserve()
    await alerts.check(now=NOW, alerter=push)
    await alerts.check(now=NOW, alerter=push)
    assert sms.await_count == len(push.alerts) == 2
    assert {call.args[0] for call in sms.await_args_list} == {UNIT, B}
    await itinerary.change_unit(visit.showing_id, B, action="resolve", now=NOW)
    async with AsyncSessionFactory() as db:
        assert (await itinerary.statuses(db, (await rows())[0]))[visit.showing_id] == {
            UNIT: "attention",
            B: "resolved",
        }


@pytest.mark.asyncio
async def test_internal_sms_only_leaves_for_live_unit_in_production(world, monkeypatch):
    from api.src.showing_bookings import outbox
    from api.src.tests.showing_helpers import store_settings

    monkeypatch.setattr(bookings, "team_phone_or_none", lambda: "+14125550190")

    async def run():
        await outbox.resident_alert_sms(UNIT, "Internal", texts=world.texts)

    await run()
    monkeypatch.setattr(outbox, "current_environment", lambda: "production")
    await run()
    await store_settings(send_mode="live", live_units=[B])
    await run()
    assert not world.texts.sent
    await store_settings(send_mode="live", live_units=[UNIT])
    await run()
    (only,) = world.texts.sent
    assert (only.to, only.line) == ("+14125550190", "ai")


@pytest.mark.asyncio
async def test_off_market_optional_unit_cancels_only_its_notice_and_keeps_event(world):
    await reserve()
    await world.send_pending()
    await change(B, off_market_on=NOW.date())
    await world.send_pending()
    visits, parties, notices = await rows()
    assert visits[0].status == "scheduled" and parties[0].status == "booked"
    assert set(visits[0].itinerary) == {UNIT}
    cancelled = [n for n in notices if n.kind == residents.CANCELLED_KIND]
    assert [(n.resident_unit, n.recipient, n.status) for n in cancelled] == [
        (B, "+14125550140", "captured")
    ]


@pytest.mark.asyncio
async def test_automatic_does_not_chain_and_one_way_links_work(world):
    async with AsyncSessionFactory() as db:
        second = await service.read_listing(db, B)
    await change(B, show_with={**second.show_with, C: RelatedUnit(mode="auto", reciprocal=False)})
    await reserve()
    assert set((await rows())[0][0].itinerary) == {UNIT, B}
    async with AsyncSessionFactory() as db:
        assert B not in (await service.read_listing(db, C)).show_with


@pytest.mark.asyncio
async def test_lead_confirmation_for_two_apartments_is_held_and_settled_together(world):
    from api.src.showing_bookings import lead_bookings
    from api.src.tests.showing_helpers import store_settings
    from api.src.zillow_leads.agent import LeadFacts, TourState

    await store_settings(lead_agent_uses_open_times=True)
    kwargs = dict(
        conversation_id="shared",
        thread_id="thread-pair",
        lead=LeadFacts(name="Alex", unit=UNIT),
        listed_units=[UNIT, B, C],
        now=NOW,
    )
    proposal = await lead_bookings.prepare_reply(
        **kwargs, tour=TourState(status="proposed", offered_units=[C])
    )
    assert proposal is None and await rows() == ([], [], [])
    visit = await lead_bookings.prepare_reply(
        **kwargs, tour=TourState(status="confirmed", start=at(16), additional_units=[C])
    )
    assert not visit.refused
    _, parties, notices = await rows()
    assert [p.requested_units for p in parties] == [[UNIT, C]]
    assert all(n.not_before > NOW for n in notices)
    await lead_bookings.after_send(visit, "sent", now=NOW)
    assert all(n.not_before <= NOW for n in (await rows())[2])
    assert len(await lead_bookings._thread_places("thread-pair", C, NOW)) == 1


@pytest.mark.asyncio
async def test_manual_changes_through_team_routes_update_the_roster(world):
    from api.src.showing_bookings import routes

    first = await reserve()
    app = world.team_app()
    app.dependency_overrides[routes.clock] = lambda: NOW
    path = "/api/showing-bookings/showings"
    async with world.client(app) as client:

        async def change_visit(action, key, **fields):
            return await client.post(
                f"{path}/{first.showing_id}/units", json={"unit": key, "action": action, **fields}
            )

        assert (await change_visit("remove", B)).status_code == 200
        assert (await change_visit("add", B)).status_code == 200
        assert (await change_visit("add", C)).status_code == 200
        assert (await change_visit("request", C, attendee_id=first.attendee_id)).status_code == 200
        assert (await change_visit("remove", C)).status_code == 409
        result = (await client.get(path)).json()
        (visit,) = result["booked"]
        assert visit["people"][0]["requested_units"] == [UNIT, C]
        assert visit["units"] == {key: "pending" for key in (UNIT, B, C)}
    await world.send_pending()
    visits, _, notices = await rows()
    assert {n.resident_unit for n in notices if n.resident_unit and n.status == "captured"} == {
        UNIT,
        B,
        C,
    }
    async with AsyncSessionFactory() as db:
        assert set((await itinerary.statuses(db, visits))[first.showing_id].values()) == {
            "captured"
        }


@pytest.mark.asyncio
async def test_shared_stale_confirmation_cannot_switch_guest_meeting_place(world):
    from api.src.showing_bookings import lead_bookings
    from api.src.tests.showing_helpers import store_settings
    from api.src.zillow_leads.agent import LeadFacts, TourState
    from api.src.zillow_leads.case import TourSlot

    await store_settings(lead_agent_uses_open_times=True)
    await reserve(B)
    draft = TourSlot(unit=UNIT, start=at(16), meeting=world.listing.address)
    result = await lead_bookings.prepare_reply(
        conversation_id="draft",
        thread_id="thread-draft",
        lead=LeadFacts(name="Sam", unit=UNIT),
        listed_units=[UNIT, B],
        tour=TourState(status="confirmed", start=at(16)),
        now=NOW,
        slot=draft,
    )
    assert result.refused and result.refusal_code == "changed_meeting"
    assert len((await rows())[1]) == 1


@pytest.mark.asyncio
async def test_grouped_announcements_show_the_actual_combined_delivery_state(world):
    early = NOW - timedelta(hours=8)
    for time in [at(16), at(17)]:
        await team_actions.book_for_caller(
            team_actions.TeamBookingRequest(unit=UNIT, start=time.isoformat(), name="Party"),
            taken_by="test",
            now=early,
        )
    await world.send_pending(NOW)
    visits, _, notices = await rows()
    assert len([n for n in notices if n.resident_unit and n.status == "captured"]) == 2
    async with AsyncSessionFactory() as db:
        states = await itinerary.statuses(db, visits)
    assert list(states.values()) == [{B: "captured", UNIT: "captured"}] * 2


@pytest.mark.asyncio
async def test_approval_required_to_suspend_resident_texts_and_public_lead_case_omits_it(world):
    from pydantic_ai import ApprovalRequired

    from api.src.sernia_ai.tools import rental_listing_tools
    from api.src.tests.test_showing_tools import ctx
    from api.src.zillow_leads.listing_data import as_listing_data

    pause = ResidentPolicy(mode="paused", start=NOW.date(), end=at(16).date())
    with pytest.raises(ApprovalRequired):
        await rental_listing_tools.rental_listing_update(ctx(), unit=B, resident_policy=pause)
    await rental_listing_tools.rental_listing_update(ctx(True), unit=B, resident_policy=pause)
    async with AsyncSessionFactory() as db:
        item = await service.read_listing(db, B)
    assert item.resident_policy == pause
    assert "resident_policy" not in as_listing_data([item], world.rules).model_dump_json()


@pytest.mark.asyncio
async def test_an_unrelated_listing_needs_another_available_host(world):
    from api.src.showing_bookings.models import ShowingAgentRecord

    visit = await reserve()
    assert not (await open_times.recheck(D, at(16), now=NOW)).ok
    async with AsyncSessionFactory() as db, db.begin():
        email = "sam@example.com"
        db.add(ShowingAgentRecord(name="Sam", email=email, busy_calendar_ids=[email], priority=2))
    other = await reserve(D, "Pat")
    assert other.showing_id != visit.showing_id
    visits, _, _ = await rows()
    assert len({showing.agent_id for showing in visits}) == 2


@pytest.mark.asyncio
async def test_failed_extra_notice_never_blocks_primary_or_silently_accepts_extra(
    world, monkeypatch
):
    from unittest.mock import AsyncMock

    from api.src.showing_bookings import outbox
    from api.src.tests.showing_helpers import store_settings

    sms = AsyncMock()
    monkeypatch.setattr(outbox, "resident_alert_sms", sms)
    monkeypatch.setenv("SHOWING_TEST_PHONES", "+14125550140,+14125550143")
    await store_settings(send_mode="test")
    world.texts.refuse("+14125550140")
    first = await reserve()
    await world.send_pending()
    await world.send_pending()
    assert sms.await_count == 1 and sms.await_args.args[0] == B
    assert (await open_times.recheck(UNIT, at(16), now=NOW)).ok
    assert not (await open_times.recheck(B, at(16), now=NOW)).ok
    await itinerary.change_unit(first.showing_id, B, now=NOW, action="resolve")
    assert (await open_times.recheck(B, at(16), now=NOW)).ok


@pytest.mark.asyncio
async def test_failed_email_join_with_an_extra_does_not_disturb_other_guests(world):
    from api.src.showing_bookings import lead_bookings
    from api.src.tests.showing_helpers import store_settings
    from api.src.zillow_leads.agent import LeadFacts, TourState

    await store_settings(lead_agent_uses_open_times=True)
    first = await reserve()
    join = await lead_bookings.prepare_reply(
        conversation_id="extra",
        thread_id="thread-extra",
        lead=LeadFacts(name="Sam", unit=UNIT),
        listed_units=[UNIT, B, C],
        tour=TourState(status="confirmed", start=at(16), additional_units=[C]),
        now=NOW,
    )
    assert join.showing_id == first.showing_id
    await lead_bookings.after_send(join, "failed", now=NOW)
    await world.send_pending(NOW + timedelta(minutes=10))
    visits, guests, notices = await rows()
    assert set(visits[0].itinerary) == {UNIT, B}
    assert [p.name for p in guests if p.status == "booked"] == ["Alex"]
    assert {n.resident_unit for n in notices if n.resident_unit and n.status == "captured"} == {
        UNIT,
        B,
    }
