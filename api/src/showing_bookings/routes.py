"""The team's API for showing bookings, under ``/api/showing-bookings``.

Signed-in Sernia users only, on every route.

- ``GET /settings`` and ``PATCH /settings``: the send mode and the live units. A
  save sends ``based_on``, the settings as the caller last read them; if they
  have changed since, nothing is saved and the answer is 409.
- ``GET /notices``: notices newest first, with their wording, status and mode,
  what each is in words, and whether it failed or is stuck (``alerts.py``).
- ``GET /notices/captured``: the captured messages a person can send, and the
  ones they no longer can, with why (``captured.py``).
- ``POST /notices/send-captured``: send the captured messages named by id, and
  answer what happened to each.
- ``POST /notices/send-pending``: run the job's steps once, as the job every
  minute does (``holds.send_pending``): release or stop the held notices, queue
  the reminders due, deliver, and alert the team about failed or stuck
  notices. Answers what it did. Outside production only, where the job is off.
- ``GET /calendar/connections``: each connected Google account, whether it can
  be used here, and whether this environment can connect calendars at all.
- ``POST /calendar/connect``: Google's consent URL for a new connection, or to
  reconnect an account. The browser comes back through
  ``calendar_callback.py``, the module's one route without sign-in.
- ``POST /calendar/connections/{id}/check``: read the account's own free/busy
  once and save the result.
- ``POST /calendar/connections/{id}/disconnect``: revoke the grant at Google,
  then mark the connection revoked.
- ``GET /calendar/candidates``: the calendars the agent form offers, read from
  Google afresh, with every calendar saved on the agent in ``agent_id``
  (``calendar_candidates.py``).
- ``PUT /settings/lead-agent``: switch the lead agent's use of open times on or
  off, changing nothing else in the settings.
- ``PUT /settings/public-booking``: open booking to the public or close it,
  changing nothing else.
- ``GET /agents``, ``POST /agents``, ``PUT /agents/{id}``,
  ``POST /agents/{id}/deactivate`` and ``.../activate``: the showing agents.
- ``POST /agents/load-samples``: add the made-up agents from ``seed.py``.
  Refused in production.
- ``GET /showings``: each unit on offer with the offers it makes now, how each
  agent's calendar was read, and the showings booked in the next 14 days with
  the people booked in each and any booking that needs the team.
- ``POST /showings/{id}/cancel``: cancel a showing and everyone in it.
- ``POST /showings/{id}/attendees/{attendee_id}/remove``: remove one person.
  Both send what ``cancelling.py`` describes; a second call changes nothing.
- ``POST /showings/bookings``: book someone who called into one of a unit's
  open times, with or without texts.
- ``POST /showings/{id}/host``: give the showing to another agent who is free.
- ``PUT /showings/{id}/attendees/{attendee_id}/attendance``: mark whether a
  person came, once the showing has started. Sends nothing.
  These three are ``team_actions.py``; a refusal answers
  ``{"detail": {"code", "message", "fields"}}``.
"""

from datetime import UTC, datetime, timedelta
from typing import Literal

import logfire
from clerk_backend_api import User
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from api.src.database.app_settings import AppSetting
from api.src.database.database import DBSession
from api.src.rental_listings.checks import RentalDataInvalid
from api.src.rental_listings.models import RentalListingRecord
from api.src.showing_bookings import (
    agents,
    alerts,
    bookings,
    calendar_candidates,
    cancelling,
    captured,
    connections,
    google_oauth,
    holds,
    itinerary,
    lines,
    open_times,
    team_actions,
    wording,
)
from api.src.showing_bookings.guard import PRODUCTION
from api.src.showing_bookings.models import (
    CalendarConnection,
    Showing,
    ShowingAgentRecord,
    ShowingAttendee,
    ShowingNotice,
)
from api.src.showing_bookings.providers import CalendarSource, EmailSender, TextSender
from api.src.showing_bookings.schema import (
    DAYS_AHEAD,
    Attendance,
    AttendeeSource,
    ConnectionStatus,
    Email,
    Notice,
    ShowingAgent,
)
from api.src.showing_bookings.settings import (
    SETTINGS_KEY,
    ShowingBookingSettings,
    current_environment,
    public_booking_on,
    read_settings,
    read_test_recipients,
)
from api.src.showing_bookings.wording import display_phone
from api.src.utils.clerk import verify_serniacapital_user


def text_sender() -> TextSender | None:
    """None sends through Quo, behind the outbox's guard. Tests replace it with a stand-in."""
    return None


def calendar_source() -> CalendarSource | None:
    """None writes to the connected Google account, behind the guard. Tests replace it."""
    return None


def email_sender() -> EmailSender | None:
    """None sends in the lead's Zillow thread, behind the guard. Tests replace it."""
    return None


def clock() -> datetime:
    """The time a team action is handled at. Tests replace it to move the clock."""
    return datetime.now(UTC)


# Showings that started this many days ago stay on the tab, so who came can be marked.
ATTENDANCE_DAYS = 3


router = APIRouter(
    prefix="/showing-bookings",
    tags=["showing-bookings"],
    dependencies=[Depends(verify_serniacapital_user)],
)


class ListedUnit(BaseModel):
    unit: str
    address: str


class SettingsView(BaseModel):
    settings: ShowingBookingSettings
    # Railway's environment name, or "local".
    environment: str
    is_production: bool
    # The test list here, shortened: "•••-0142", "p…@example.com".
    test_recipients: list[str]
    # Whether the public booking routes answer here.
    public_booking_on: bool
    # Every rental listing, for the units that can be live.
    listings: list[ListedUnit]


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    settings: ShowingBookingSettings
    based_on: ShowingBookingSettings


def _shortened(address: str) -> str:
    if "@" in address:
        name, domain = address.split("@", 1)
        return f"{name[:1]}…@{domain}"
    return f"•••-{address[-4:]}"


@router.get("/settings", response_model=SettingsView)
async def get_settings(session: DBSession):
    try:
        settings = await read_settings(session)
    except Exception:
        logfire.exception("showing bookings: settings could not be loaded")
        raise HTTPException(503, "Settings could not be loaded. Try again.") from None
    environment = current_environment()
    listings = await session.execute(
        select(RentalListingRecord.unit, RentalListingRecord.address).order_by(
            RentalListingRecord.unit
        )
    )
    return SettingsView(
        settings=settings,
        environment=environment or "local",
        is_production=environment == PRODUCTION,
        test_recipients=sorted(_shortened(address) for address in read_test_recipients()),
        public_booking_on=public_booking_on(settings, environment),
        listings=[ListedUnit(unit=unit, address=address) for unit, address in listings],
    )


@router.patch("/settings", response_model=ShowingBookingSettings)
async def update_settings(
    body: SettingsUpdate, session: DBSession, user: User = Depends(verify_serniacapital_user)
):
    new = body.settings
    # Create the row if absent, then lock it, so two first saves cannot both win.
    current = await read_settings(session)
    await session.execute(
        insert(AppSetting)
        .values(key=SETTINGS_KEY, value=current.model_dump())
        .on_conflict_do_nothing(index_elements=["key"])
    )
    row = await session.scalar(
        select(AppSetting).where(AppSetting.key == SETTINGS_KEY).with_for_update()
    )
    stored = ShowingBookingSettings.model_validate(row.value)
    # The lead agent's switch and the public booking switch have their own
    # routes, and the public limits are changed in the row itself; all three are
    # kept as stored here, so a send-mode screen loaded before one of them moved
    # neither undoes it nor is refused.
    switch = {
        "lead_agent_uses_open_times": stored.lead_agent_uses_open_times,
        "public_booking_enabled": stored.public_booking_enabled,
        "public_limits": stored.public_limits,
    }
    if stored != body.based_on.model_copy(update=switch):
        raise HTTPException(409, "Settings changed elsewhere. Reload before saving.")
    if new.live_units:
        # Save each live unit as its listing spells it, and refuse one with no listing.
        # One that is live already stays as it is, so a listing that is gone never
        # stands in the way of a save.
        known = {unit.casefold(): unit for unit in stored.live_units}
        known |= {
            unit.casefold(): unit
            for unit in await session.scalars(select(RentalListingRecord.unit))
        }
        unknown = [unit for unit in new.live_units if unit.casefold() not in known]
        if unknown:
            raise HTTPException(422, f"No rental listing for: {', '.join(unknown)}.")
        new = new.model_copy(
            update={"live_units": [known[unit.casefold()] for unit in new.live_units]}
        )
    new = new.model_copy(update=switch)
    row.value = new.model_dump()
    await session.commit()
    logfire.info("showing bookings: settings updated", user_id=user.id, **new.model_dump())
    return new


@router.get("/notices", response_model=list[Notice])
async def list_notices(session: DBSession, limit: int = Query(100, ge=1, le=500)):
    holder = aliased(ShowingNotice)
    rows = await session.execute(
        select(
            ShowingNotice,
            func.coalesce(ShowingNotice.resident_unit, Showing.unit).label("unit"),
            Showing.starts_at,
            holder.delivered_at,
        )
        .join(Showing, Showing.id == ShowingNotice.showing_id)
        .outerjoin(holder, holder.id == ShowingNotice.waits_for_notice_id)
        .order_by(ShowingNotice.id.desc())
        .limit(limit)
    )
    now = datetime.now(UTC)
    return [
        Notice(
            id=notice.id,
            kind=notice.kind,
            kind_label=wording.notice_label(notice.kind),
            channel=notice.channel,
            from_line=lines.line_for(notice.kind) if notice.channel == "sms" else None,
            showing_id=notice.showing_id,
            attendee_id=notice.attendee_id,
            unit=unit,
            showing_starts_at=starts_at,
            recipient=notice.recipient,
            recipient_key=notice.recipient_key,
            wording=wording.notice_text(notice.channel, notice.payload),
            payload=notice.payload,
            status=notice.status,
            mode=notice.mode,
            guard_reason=notice.guard_reason,
            send_approved_by=notice.send_approved_by,
            send_approved_at=notice.send_approved_at,
            not_before=notice.not_before,
            attempts=notice.attempts,
            provider_status=notice.provider_status,
            last_error=notice.last_error,
            created_at=notice.created_at,
            delivered_at=notice.delivered_at,
            attention=notice.alert_reason
            or alerts.attention_of(notice, now, holder_delivered_at=holder_delivered_at),
            alerted_at=notice.alerted_at,
        )
        for notice, unit, starts_at, holder_delivered_at in rows
    ]


@router.get("/notices/captured", response_model=list[captured.CapturedNotice])
async def list_captured(session: DBSession, now: datetime = Depends(clock)):
    return await captured.list_captured(session, now=now)


@router.post("/notices/send-captured", response_model=captured.SendReport)
async def send_captured(
    body: captured.SendRequest,
    user: User = Depends(verify_serniacapital_user),
    now: datetime = Depends(clock),
    texts: TextSender | None = Depends(text_sender),
    calendar: CalendarSource | None = Depends(calendar_source),
    emails: EmailSender | None = Depends(email_sender),
):
    """Send captured messages by hand. In production they go in any send mode;
    elsewhere only the ones to the test list leave."""
    report = await captured.send(
        body.ids, by=_sernia_email(user), now=now, texts=texts, calendar=calendar, emails=emails
    )
    logfire.info(
        "showing bookings: captured messages sent by hand",
        user_id=user.id,
        notice_ids=body.ids,
        sent=report.count("sent"),
        waiting=report.count("waiting"),
        unknown=report.count("unknown"),
        not_sent=report.count("not_sent"),
        kept=report.count("kept"),
        handled=report.count("handled"),
    )
    return report


@router.post("/notices/send-pending", response_model=holds.SendPendingReport)
async def send_pending(user: User = Depends(verify_serniacapital_user)):
    if current_environment() == PRODUCTION:
        raise HTTPException(403, "In production the job every minute does this.")
    report = await holds.send_pending(now=datetime.now(UTC))
    logfire.info(
        "showing bookings: send pending run by hand", user_id=user.id, **report.model_dump()
    )
    return report


# ---------------------------------------------------------------------------
# Calendar connections
# ---------------------------------------------------------------------------


class ConnectionView(BaseModel):
    """One connected Google account, as the Connections section shows it."""

    id: int
    google_email: str
    status: ConnectionStatus
    has_showings_calendar: bool
    # The Sernia email of the team member who connected it.
    connected_by: str
    connected_at: datetime
    last_read_at: datetime | None
    # Empty until the first read.
    last_read_ok: bool | None
    last_error: str | None
    # False when this environment cannot use it: lost or revoked, no Google
    # client here, or no key to read its token (as in a preview).
    usable_here: bool
    unusable_reason: str | None
    # True when reconnecting would add a permission the calendar picker uses:
    # on the connection it reads through, when one was not granted.
    reconnect_adds_permissions: bool


class ConnectionsView(BaseModel):
    # Whether a calendar can be connected here, and why not.
    can_connect: bool
    setup_problem: str | None
    connections: list[ConnectionView]


class ConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The page's own origin; Google sends the browser back there.
    origin: str = Field(max_length=200)
    # The account to preselect on Google's screen, for a reconnect.
    account: Email | None = None


class ConnectStart(BaseModel):
    url: str


def _connection_view(
    connection: CalendarConnection, rows: list[CalendarConnection]
) -> ConnectionView:
    reason = connections.unusable_reason(connection)
    picked = agents.team_connection(rows)
    return ConnectionView(
        id=connection.id,
        google_email=connection.google_email,
        status=connection.status,
        has_showings_calendar=bool(connection.showings_calendar_id),
        connected_by=connection.connected_by,
        connected_at=connection.connected_at,
        last_read_at=connection.last_read_at,
        last_read_ok=connection.last_read_ok,
        last_error=connection.last_error,
        usable_here=reason is None,
        unusable_reason=reason,
        reconnect_adds_permissions=(
            reason is None
            and picked is not None
            and picked.id == connection.id
            and not set(google_oauth.PICKER_SCOPES) <= set(connection.scopes)
        ),
    )


def _sernia_email(user: User) -> str:
    """The person's verified Sernia email, or their user id when there is none."""
    for address in getattr(user, "email_addresses", None) or []:
        verification = getattr(address, "verification", None)
        if address.email_address.endswith("@serniacapital.com") and (
            verification is not None and verification.status == "verified"
        ):
            return address.email_address
    return user.id


async def _connection_rows(session: AsyncSession) -> list[CalendarConnection]:
    return list(await session.scalars(select(CalendarConnection)))


async def _connection_view_by_id(session: AsyncSession, connection_id: int) -> ConnectionView:
    connection = await session.get(CalendarConnection, connection_id)
    if connection is None:
        raise HTTPException(404, "No such calendar connection.")
    return _connection_view(connection, await _connection_rows(session))


@router.get("/calendar/connections", response_model=ConnectionsView)
async def list_connections(session: DBSession):
    found = await session.scalars(
        # Working ones first, then lost ones, which need a reconnect, then disconnected ones.
        select(CalendarConnection).order_by(
            case(
                (CalendarConnection.status == "connected", 0),
                (CalendarConnection.status == "lost", 1),
                else_=2,
            ),
            CalendarConnection.google_email,
        )
    )
    rows = list(found)
    problem = connections.setup_problem()
    return ConnectionsView(
        can_connect=problem is None,
        setup_problem=problem,
        connections=[_connection_view(row, rows) for row in rows],
    )


@router.post("/calendar/connect", response_model=ConnectStart)
async def start_connection(body: ConnectRequest, user: User = Depends(verify_serniacapital_user)):
    try:
        url = connections.start_connect(
            user_id=user.id, by=_sernia_email(user), origin=body.origin, account=body.account
        )
    except connections.NotConfigured as problem:
        raise HTTPException(409, str(problem)) from None
    except ValueError as refused:
        raise HTTPException(400, str(refused)) from None
    logfire.info("showing bookings: calendar connection started", user_id=user.id)
    return ConnectStart(url=url)


@router.post("/calendar/connections/{connection_id}/check", response_model=ConnectionView)
async def check_connection(connection_id: int, session: DBSession):
    try:
        await connections.check_connection(connection_id, now=datetime.now(UTC))
    except LookupError:
        raise HTTPException(404, "No such calendar connection.") from None
    except connections.ConnectionUnusable as unusable:
        raise HTTPException(409, str(unusable)) from None
    return await _connection_view_by_id(session, connection_id)


@router.post("/calendar/connections/{connection_id}/disconnect", response_model=ConnectionView)
async def disconnect_connection(
    connection_id: int, session: DBSession, user: User = Depends(verify_serniacapital_user)
):
    try:
        await connections.disconnect(connection_id, user_id=user.id)
    except LookupError:
        raise HTTPException(404, "No such calendar connection.") from None
    except connections.CannotDisconnect as refused:
        raise HTTPException(409, str(refused)) from None
    return await _connection_view_by_id(session, connection_id)


@router.get("/calendar/candidates", response_model=calendar_candidates.CalendarCandidates)
async def list_calendar_candidates(agent_id: int | None = None):
    try:
        return await calendar_candidates.candidates(agent_id, now=datetime.now(UTC))
    except LookupError:
        raise HTTPException(404, "No such showing agent.") from None


# ---------------------------------------------------------------------------
# The lead agent's switch
# ---------------------------------------------------------------------------


class LeadAgentSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lead_agent_uses_open_times: bool


class PublicBookingSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    public_booking_enabled: StrictBool


@router.put("/settings/public-booking", response_model=SettingsView)
async def set_public_booking_switch(
    body: PublicBookingSwitch, session: DBSession, user: User = Depends(verify_serniacapital_user)
):
    """Open or close booking to the public, changing nothing else in the settings."""
    try:
        current = await read_settings(session)
    except Exception:
        logfire.exception("showing bookings: settings could not be loaded")
        raise HTTPException(503, "Settings could not be loaded. Try again.") from None
    await session.execute(
        insert(AppSetting)
        .values(key=SETTINGS_KEY, value=current.model_dump())
        .on_conflict_do_nothing(index_elements=["key"])
    )
    row = await session.scalar(
        select(AppSetting).where(AppSetting.key == SETTINGS_KEY).with_for_update()
    )
    new = ShowingBookingSettings.model_validate(row.value).model_copy(
        update={"public_booking_enabled": body.public_booking_enabled}
    )
    row.value = new.model_dump()
    await session.commit()
    logfire.info(
        "showing bookings: public booking switched",
        user_id=user.id,
        public_booking_enabled=body.public_booking_enabled,
        on=public_booking_on(new, current_environment()),
    )
    return await get_settings(session)


@router.put("/settings/lead-agent", response_model=ShowingBookingSettings)
async def set_lead_agent_switch(
    body: LeadAgentSwitch, session: DBSession, user: User = Depends(verify_serniacapital_user)
):
    """Change only the lead agent's switch, so it cannot undo another change to the settings."""
    try:
        current = await read_settings(session)
    except Exception:
        logfire.exception("showing bookings: settings could not be loaded")
        raise HTTPException(503, "Settings could not be loaded. Try again.") from None
    await session.execute(
        insert(AppSetting)
        .values(key=SETTINGS_KEY, value=current.model_dump())
        .on_conflict_do_nothing(index_elements=["key"])
    )
    row = await session.scalar(
        select(AppSetting).where(AppSetting.key == SETTINGS_KEY).with_for_update()
    )
    new = ShowingBookingSettings.model_validate(row.value).model_copy(
        update={"lead_agent_uses_open_times": body.lead_agent_uses_open_times}
    )
    row.value = new.model_dump()
    await session.commit()
    logfire.info(
        "showing bookings: lead agent open times switched",
        user_id=user.id,
        on=body.lead_agent_uses_open_times,
    )
    return new


# ---------------------------------------------------------------------------
# Showing agents
# ---------------------------------------------------------------------------


class AgentView(ShowingAgent):
    """An agent as the Agents section shows it."""

    id: int
    # The account that reads this agent's calendars: their own connection, or
    # the team's when none is chosen. Empty when there is none.
    reads_through: str | None


def _agent_view(record: ShowingAgentRecord, rows: list[CalendarConnection]) -> AgentView:
    connection = agents.connection_for(record, rows)
    return AgentView(
        id=record.id,
        reads_through=connection.google_email if connection is not None else None,
        **agents.as_agent(record).model_dump(),
    )


def _refused(invalid: agents.AgentInvalid) -> HTTPException:
    return HTTPException(422, {"message": "Not saved.", "problems": invalid.problems})


@router.get("/agents", response_model=list[AgentView])
async def list_agents(session: DBSession):
    rows = await _connection_rows(session)
    return [_agent_view(record, rows) for record in await agents.list_agents(session)]


@router.post("/agents", response_model=AgentView, status_code=201)
async def add_agent(
    body: ShowingAgent, session: DBSession, user: User = Depends(verify_serniacapital_user)
):
    try:
        record = await agents.add_agent(session, body)
    except agents.AgentInvalid as invalid:
        raise _refused(invalid) from None
    logfire.info("showing bookings: agent added", agent_id=record.id, user_id=user.id)
    return _agent_view(record, await _connection_rows(session))


@router.put("/agents/{agent_id}", response_model=AgentView)
async def change_agent(
    agent_id: int,
    body: ShowingAgent,
    session: DBSession,
    user: User = Depends(verify_serniacapital_user),
):
    try:
        record = await agents.change_agent(session, agent_id, body)
    except LookupError:
        raise HTTPException(404, "No such showing agent.") from None
    except agents.AgentInvalid as invalid:
        raise _refused(invalid) from None
    logfire.info("showing bookings: agent changed", agent_id=agent_id, user_id=user.id)
    return _agent_view(record, await _connection_rows(session))


async def _set_active(session: AsyncSession, agent_id: int, active: bool, user: User) -> AgentView:
    try:
        record = await agents.set_active(session, agent_id, active)
    except LookupError:
        raise HTTPException(404, "No such showing agent.") from None
    logfire.info(
        "showing bookings: agent active changed", agent_id=agent_id, active=active, user_id=user.id
    )
    return _agent_view(record, await _connection_rows(session))


@router.post("/agents/{agent_id}/deactivate", response_model=AgentView)
async def deactivate_agent(
    agent_id: int, session: DBSession, user: User = Depends(verify_serniacapital_user)
):
    return await _set_active(session, agent_id, False, user)


@router.post("/agents/{agent_id}/activate", response_model=AgentView)
async def activate_agent(
    agent_id: int, session: DBSession, user: User = Depends(verify_serniacapital_user)
):
    return await _set_active(session, agent_id, True, user)


class SamplesAdded(BaseModel):
    added: list[str]


@router.post("/agents/load-samples", response_model=SamplesAdded)
async def load_sample_agents(session: DBSession, user: User = Depends(verify_serniacapital_user)):
    """Add the made-up agents, so a preview can show open times. Never in production."""
    if current_environment() == PRODUCTION:
        raise HTTPException(403, "Sample agents are never added in production.")
    added = await agents.add_sample_agents(session)
    logfire.info("showing bookings: sample agents loaded", added=len(added), user_id=user.id)
    return SamplesAdded(added=added)


# ---------------------------------------------------------------------------
# Showings and open times
# ---------------------------------------------------------------------------


class BookedPersonView(BaseModel):
    requested_units: list[str] = []
    """One person booked into a showing, as the team sees them."""

    id: int
    name: str
    # "412-555-0117", or "no mobile".
    mobile: str
    email: str | None
    source: AttendeeSource
    # False for someone booked without texts: a cancellation sends them none.
    texts_accepted: bool
    # Set when the booking needs a call, such as "confirmation_undelivered".
    attention_reason: str | None
    # Whether they came: "unknown" until the team marks it after the start.
    attendance: Attendance
    # Booked by the lead agent from an email thread and the lead has not yet
    # added their details through their link: no texts or invite until then.
    details_pending: bool = False
    # The lead conversation whose reply booked the place, for a link to it.
    lead_conversation_id: str | None = None


class BookedShowingView(BaseModel):
    meeting: str = ""
    units: dict[str, str] = {}
    resident_issues: dict[str, str] = {}
    id: int
    unit: str
    starts_at: datetime
    host_id: int
    host_name: str
    attendees: int
    capacity: int
    # The people booked, in the order they booked.
    people: list[BookedPersonView]
    # Started showings can no longer be cancelled.
    started: bool
    # Why the unit's residents were not texted about it, such as "lookup_failed".
    resident_attention: str | None = None


class ShowingsView(BaseModel):
    open_times: open_times.OpenTimes
    # Scheduled showings from 3 days ago (so who came can be marked) to 14 days
    # out, earliest first.
    booked: list[BookedShowingView]


@router.get("/showings", response_model=ShowingsView)
async def list_showings(session: DBSession, now: datetime = Depends(clock)):
    try:
        found = await open_times.open_times(now=now, session=session)
    except RentalDataInvalid as invalid:
        raise HTTPException(
            409,
            {"message": "Rental listing data fails its checks.", "problems": invalid.problems},
        ) from None
    attendees = (
        select(ShowingAttendee.showing_id, func.count().label("count"))
        .where(ShowingAttendee.status == "booked")
        .group_by(ShowingAttendee.showing_id)
        .subquery()
    )
    rows = await session.execute(
        select(Showing, ShowingAgentRecord.name, func.coalesce(attendees.c.count, 0))
        .join(ShowingAgentRecord, ShowingAgentRecord.id == Showing.agent_id)
        .outerjoin(attendees, attendees.c.showing_id == Showing.id)
        .where(
            Showing.status == "scheduled",
            Showing.starts_at > now - timedelta(days=ATTENDANCE_DAYS),
            Showing.starts_at <= now + timedelta(days=DAYS_AHEAD),
        )
        .order_by(Showing.starts_at, Showing.unit)
    )
    showings = [(showing, name, count) for showing, name, count in rows]
    people: dict[int, list[BookedPersonView]] = {}
    if showings:
        for person in await session.scalars(
            select(ShowingAttendee)
            .where(
                ShowingAttendee.showing_id.in_([showing.id for showing, *_ in showings]),
                ShowingAttendee.status == "booked",
            )
            .order_by(ShowingAttendee.id)
        ):
            people.setdefault(person.showing_id, []).append(
                BookedPersonView(
                    id=person.id,
                    name=person.name,
                    requested_units=person.requested_units,
                    mobile=display_phone(person.mobile),
                    email=person.email,
                    source=person.source,
                    texts_accepted=person.texts_accepted,
                    attention_reason=person.attention_reason,
                    attendance=person.attendance,
                    details_pending=person.source == "lead_agent"
                    and person.texts_consent_at is None,
                    lead_conversation_id=person.lead_conversation_id,
                )
            )
    states = await itinerary.statuses(session, [row[0] for row in showings])
    return ShowingsView(
        open_times=found,
        booked=[
            BookedShowingView(
                id=showing.id,
                unit=showing.unit,
                meeting=showing.meeting,
                units=states[showing.id],
                resident_issues={
                    key: data["attention"]
                    for key, data in showing.itinerary.items()
                    if data.get("attention")
                },
                starts_at=showing.starts_at,
                host_id=showing.agent_id,
                host_name=name,
                attendees=count,
                capacity=showing.capacity,
                people=people.get(showing.id, []),
                started=showing.starts_at <= now,
                resident_attention=showing.resident_attention,
            )
            for showing, name, count in showings
        ],
    )


class ChangeUnit(BaseModel):
    unit: str
    action: Literal["add", "remove", "resolve", "request"] = "add"
    attendee_id: int | None = None


@router.post("/showings/{showing_id}/units")
async def change_unit(
    showing_id: int,
    body: ChangeUnit,
    user: User = Depends(verify_serniacapital_user),
    now: datetime = Depends(clock),
):
    try:
        message = await itinerary.change_unit(
            showing_id, body.unit, action=body.action, attendee_id=body.attendee_id, now=now
        )
    except bookings.Refused as exc:
        raise HTTPException(exc.status, exc.detail()) from exc
    logfire.info(
        "showing units changed",
        showing_id=showing_id,
        unit=body.unit,
        action=body.action,
        user_id=user.id,
    )
    return {"message": message}


async def _team_cancel(action, user: User, **fields) -> cancelling.TeamCancel:
    try:
        result = await action
    except cancelling.NotFound:
        raise HTTPException(404, "No such showing or person.") from None
    except cancelling.Started:
        raise HTTPException(
            409, "This showing has started; it can no longer be cancelled."
        ) from None
    logfire.info("showing bookings: team cancellation", user_id=user.id, **fields)
    return result


@router.post("/showings/{showing_id}/cancel", response_model=cancelling.TeamCancel)
async def cancel_showing(
    showing_id: int,
    user: User = Depends(verify_serniacapital_user),
    now: datetime = Depends(clock),
    texts: TextSender | None = Depends(text_sender),
):
    """Cancel the showing and everyone in it: their texts, invites and the host's event."""
    return await _team_cancel(
        cancelling.cancel_showing(showing_id, now=now, texts=texts), user, showing_id=showing_id
    )


@router.post(
    "/showings/{showing_id}/attendees/{attendee_id}/remove", response_model=cancelling.TeamCancel
)
async def remove_attendee(
    showing_id: int,
    attendee_id: int,
    user: User = Depends(verify_serniacapital_user),
    now: datetime = Depends(clock),
    texts: TextSender | None = Depends(text_sender),
):
    """Remove one person, with the team's cancellation text; the last one cancels the showing."""
    return await _team_cancel(
        cancelling.remove_attendee(showing_id, attendee_id, now=now, texts=texts),
        user,
        showing_id=showing_id,
        attendee_id=attendee_id,
    )


# ---------------------------------------------------------------------------
# The team's other actions (team_actions.py)
# ---------------------------------------------------------------------------


def _refusal(refused: bookings.Refused) -> HTTPException:
    return HTTPException(refused.status, refused.detail())


@router.post("/showings/bookings", response_model=team_actions.TeamBooking, status_code=201)
async def book_for_caller(
    body: team_actions.TeamBookingRequest,
    user: User = Depends(verify_serniacapital_user),
    now: datetime = Depends(clock),
    texts: TextSender | None = Depends(text_sender),
):
    """Book someone who called into one of a unit's open times, with or without texts."""
    try:
        result = await team_actions.book_for_caller(
            body, taken_by=_sernia_email(user), now=now, texts=texts
        )
    except bookings.Refused as refused:
        raise _refusal(refused) from None
    logfire.info(
        "showing bookings: booking added by the team",
        user_id=user.id,
        showing_id=result.showing_id,
        attendee_id=result.attendee_id,
        texts=result.texts_accepted,
    )
    return result


@router.post("/showings/{showing_id}/host", response_model=team_actions.HostChange)
async def change_host(
    showing_id: int,
    body: team_actions.HostChangeRequest,
    user: User = Depends(verify_serniacapital_user),
    now: datetime = Depends(clock),
    texts: TextSender | None = Depends(text_sender),
):
    """Give the showing to another agent who is free then. Prospects are told nothing;
    within 2 hours of the start both hosts are texted."""
    try:
        result = await team_actions.change_host(showing_id, body.agent_id, now=now, texts=texts)
    except bookings.Refused as refused:
        raise _refusal(refused) from None
    logfire.info(
        "showing bookings: host changed by the team",
        user_id=user.id,
        showing_id=showing_id,
        agent_id=body.agent_id,
    )
    return result


@router.put(
    "/showings/{showing_id}/attendees/{attendee_id}/attendance",
    response_model=team_actions.AttendanceMark,
)
async def mark_attendance(
    showing_id: int,
    attendee_id: int,
    body: team_actions.AttendanceRequest,
    user: User = Depends(verify_serniacapital_user),
    now: datetime = Depends(clock),
):
    """Mark whether a person came, once the showing has started. Sends nothing."""
    try:
        result = await team_actions.mark_attendance(
            showing_id, attendee_id, body.attendance, now=now
        )
    except bookings.Refused as refused:
        raise _refusal(refused) from None
    logfire.info(
        "showing bookings: attendance marked",
        user_id=user.id,
        showing_id=showing_id,
        attendee_id=attendee_id,
    )
    return result
