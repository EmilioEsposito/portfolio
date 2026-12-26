"""ClickUp dates, which are milliseconds since 1970, as Sernia's days in Pittsburgh."""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def _to_ms(value: str, time_of_day: time) -> int:
    """Read an ISO date or datetime. One without an offset is Eastern time."""
    try:
        at = datetime.combine(date.fromisoformat(value), time_of_day)
    except ValueError:
        at = datetime.fromisoformat(value)
    if at.tzinfo is None:
        at = at.replace(tzinfo=ET)
    return int(at.timestamp() * 1000)


def due_ms(value: str) -> int:
    """The due date to save.

    ClickUp moves a due date without a time to 4 AM on the day it falls on for the
    user who owns the API key. Midnight UTC is still the day before in Pittsburgh, so
    tasks were due a day early. Noon Eastern is the same day in every US time zone.
    """
    return _to_ms(value, time(12))


def day_start_ms(value: str) -> int:
    """The start of a day, for due-date filters."""
    return _to_ms(value, time())


def due_day(ms: str | int) -> str:
    """The day a task is due, as people in Pittsburgh see it."""
    return datetime.fromtimestamp(int(ms) / 1000, ET).strftime("%Y-%m-%d")
