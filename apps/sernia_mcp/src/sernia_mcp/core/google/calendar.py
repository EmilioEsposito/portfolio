"""Read events on a bound calendar using the caller's Eastern time window."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from googleapiclient.discovery import build

from sernia_mcp.clients.google_auth import get_delegated_credentials

CALENDAR_SCOPES = ["https://www.googleapis.com/auth/calendar"]


def _get_calendar_service(user_email: str):
    creds = get_delegated_credentials(user_email=user_email, scopes=CALENDAR_SCOPES)
    return build("calendar", "v3", credentials=creds)


@dataclass(frozen=True)
class CalendarReads:
    service: Callable[[], Awaitable[Any]]
    clock: Callable[[], datetime]

    async def google_list_calendar_events(self, days_ahead: int = 7, days_behind: int = 0) -> str:
        """Read primary calendar events, including today from midnight Eastern."""
        service = await self.service()
        now = self.clock()
        start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        time_min = start_of_today - timedelta(days=days_behind)
        time_max = now + timedelta(days=days_ahead)

        request = service.events().list(
            calendarId="primary",
            timeMin=time_min.isoformat(),
            timeMax=time_max.isoformat(),
            maxResults=50,
            singleEvents=True,
            orderBy="startTime",
        )
        events_result = await asyncio.to_thread(request.execute)
        events = events_result.get("items", [])

        if not events:
            behind_str = f" (including {days_behind} days back)" if days_behind else ""
            return f"No calendar events in the next {days_ahead} days{behind_str}."

        lines: list[str] = []
        for event in events:
            start = event["start"].get("dateTime", event["start"].get("date"))
            end = event["end"].get("dateTime", event["end"].get("date"))
            summary = event.get("summary", "(no title)")
            event_id = event.get("id", "?")
            attendees = event.get("attendees", [])
            attendee_str = (
                ", ".join(a.get("email", "?") for a in attendees) if attendees else "none"
            )
            lines.append(
                f"- {summary}\n"
                f"  Start: {start} | End: {end}\n"
                f"  Event ID: {event_id}\n"
                f"  Attendees: {attendee_str}"
            )
        return "\n".join(lines)


async def list_calendar_events_core(
    *, user_email: str, days_ahead: int = 7, days_behind: int = 0
) -> str:
    return await CalendarReads(
        service=lambda: asyncio.to_thread(_get_calendar_service, user_email),
        clock=lambda: datetime.now(tz=ZoneInfo("America/New_York")),
    ).google_list_calendar_events(days_ahead, days_behind)
