"""What a rental listing and the showing rules look like, wherever they are stored.

These are the shapes code depends on. The database rows (``models.py``) are
read into them and every save goes through them, so a value of the wrong type
or an unknown field never reaches a reader.
"""

from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_WEEKDAYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class PreferredWindow(BaseModel):
    """Start times we would like a showing to land on: a nudge, never a limit."""

    model_config = ConfigDict(extra="forbid")

    days: list[Weekday]
    start: time
    end: time  # the last preferred start time, included

    def covers(self, local: datetime) -> bool:
        return _WEEKDAYS[local.weekday()] in self.days and self.start <= local.time() <= self.end


class RelatedUnit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["auto", "offer"]
    reciprocal: bool = True


class ResidentPolicy(BaseModel):
    """Team-only instruction. Dates refer to the showing in local time."""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["normal", "vacant", "paused"] = "normal"
    start: date | None = None
    end: date | None = None

    def for_day(self, day: date) -> str:
        if self.mode == "paused" and not (
            self.start and self.end and self.start <= day <= self.end
        ):
            return "normal"
        return self.mode


class RentalListing(BaseModel):
    """One unit's listing: the next lease on offer, and what may be said about the unit.

    A unit has one listing, reused each time the unit goes back on offer. It
    is not a record of the unit itself or of who lives there now: the current
    lease and rent are kept in the property management system, not here.

    Three kinds of free text, kept apart because they are used differently:

    - ``listing_description`` is the ad's description as published on Zillow,
      copied as is: what a lead has already read. Re-syncing the ad replaces
      it and leaves the facts alone.
    - ``public_facts`` may be repeated to anyone: what the ad does not say,
      or a correction to it.
    - ``internal_notes`` are for making decisions and are not repeated
      outside the team: a resident who wants two days' notice, a lease start
      that can move under a condition. Only low-stakes notes belong here.

    When they differ, the typed terms (``asking_rent``, the
    ``next_lease_start_*`` dates, ``virtual_tours_allowed``,
    ``off_market_on``) win over both kinds of public text, and a public fact
    wins over the description. Anything that would matter if it leaked (an
    access code, a phone number) is refused by ``checks.py`` in all three.
    """

    model_config = ConfigDict(extra="forbid")

    unit: str
    show_with: dict[str, RelatedUnit] = Field(default_factory=dict)
    resident_policy: ResidentPolicy = Field(default_factory=ResidentPolicy)
    address: str = ""
    # The terms of the next lease on offer. Not the current resident's rent or
    # lease: a unit let at 1,000 today can be on offer at 1,200.
    asking_rent: int | None = None
    next_lease_start_earliest: date | None = None
    next_lease_start_latest: date | None = None
    virtual_tours_allowed: bool = False
    # From this date the unit is no longer on offer, usually because the next
    # lease is signed. Cleared when it goes back on offer.
    off_market_on: date | None = None
    # Hours of notice before a showing of this unit, when its resident needs
    # more than the showing rules give every unit. Empty uses the rules' notice;
    # a value shorter than the rules' has no effect.
    showing_notice_hours: int | None = None
    # The unit's Zillow ad, which keeps its address from one season to the
    # next: the page a lead sees, and the Zillow Rental Manager page where the
    # team edits it. For the team and the general agent's ad check. The lead
    # agent is not given either.
    zillow_listing_url_public_view: str = ""
    zillow_listing_url_internal_editor_view: str = ""
    preferred_showing_times: list[PreferredWindow] = Field(default_factory=list)
    # The ad's description as published on Zillow, several lines, copied as is.
    listing_description: str = ""
    public_facts: list[str] = Field(default_factory=list)
    internal_notes: list[str] = Field(default_factory=list)


class ShowingRules(BaseModel):
    """The limits on showings that apply to every unit."""

    model_config = ConfigDict(extra="forbid")

    timezone: str = "America/New_York"
    # The earliest and latest time of day a showing may start.
    earliest_start: time = time(9, 0)
    latest_start: time = time(18, 0)
    blackout_dates: list[date] = Field(default_factory=list)
    # The least notice before a showing, in hours, so a resident is told in
    # time. A listing may ask for more (``RentalListing.showing_notice_hours``).
    showing_notice_hours: int = 24


class Change(BaseModel):
    """One saved change, as the history shows it."""

    subject: str  # the listing's unit, or "showing_rules"
    changed_at: datetime
    changed_by: str
    source: str | None
    snapshot: dict  # the listing, or the rules, as they were after the change
