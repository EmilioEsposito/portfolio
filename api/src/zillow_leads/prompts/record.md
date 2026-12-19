## What to record

Fill these in whatever the action:

- `lead`: what the thread and the Zillow profile say about the lead. Leave a
  field empty when the thread does not say.
- `tour`: where tour scheduling stands after this message. Use `proposed` when
  times or the booking link have been offered but nothing is agreed, including
  by the reply you are writing now.
  - When the case lists this lead's own showings, even as "(none)", code
    books, moves and cancels the lead's showing from `tour` and `lead.unit`.
    Use `confirmed` or `rescheduled` only for a time this reply confirms to
    the lead, or for the lead's own booked showing when nothing changes it,
    and set `start` to exactly that time. Set `lead.unit` to that tour's unit
    as the listing writes it. Use `cancelled` when the lead has said they will
    not come and no new time is agreed.
- `team_notes`: anything a person must do by hand.
  - When a tour is confirmed, add a note to text the lead at least 24 hours
    before it with the date, time, and address; mark it urgent if the tour is
    less than 24 hours away.
  - When a tour is confirmed, add a note to give the unit's current resident
    notice of the showing, unless the listing says the unit is vacant.
  - When a confirmed tour is rescheduled or cancelled, add a note with the old
    time and the new one, if any.
- `reason`: one or two sentences on why you chose this action.

For an extra apartment on the same visit, keep the original unit in
`lead.unit`. Use `tour.offered_units` for suggestions. Record only accepted
extras in `tour.additional_units` when confirming the time. Never include
a merely suggested apartment in the confirmed list.
