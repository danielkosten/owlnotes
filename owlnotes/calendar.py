"""Calendar matching, as an interface you can leave unimplemented.

owlnotes never talks to a calendar itself. It asks a `CalendarProvider` for the
events around a recording and picks the one that best fits. Ship nothing and
you get `NullCalendarProvider`: every recording is named after its source app
and its start time, which is a perfectly usable note.

What a calendar buys you, when you wire one up:

- a real title instead of "Zoom call 14:03"
- the attendee list, as fact rather than as a guess
- a folder to file the note in, per calendar

The rules in `best_event` are worth more than they look, because each one is
an incident rather than theory. Read them before writing your own matcher.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

# An event that starts this soon after the recording counts as already started.
# Recording often begins a few seconds before the hour.
START_GRACE = timedelta(minutes=5)


@dataclass(frozen=True)
class Attendee:
    email: str = ""
    display_name: str = ""
    declined: bool = False
    # True for your own row on the invite. Most calendar APIs mark it (Google
    # sends `"self": true`); it is what tells "I declined" from "a guest did".
    is_self: bool = False

    @property
    def label(self) -> str:
        return self.display_name or self.email


@dataclass(frozen=True)
class CalendarEvent:
    summary: str
    start: datetime
    end: datetime
    calendar_id: str = ""
    attendees: list[Attendee] = field(default_factory=list)


@runtime_checkable
class CalendarProvider(Protocol):
    """The whole contract. One method, no state, no exceptions expected.

    `find_event` is given the recording's own window and returns the event it
    believes was being recorded, or `None`. Raising is allowed but costs you
    nothing extra — the daemon treats any failure as "no event", because a
    transcript is worth more than a title.
    """

    def find_event(self, start: datetime, end: datetime) -> CalendarEvent | None: ...


class NullCalendarProvider:
    """The default. Always `None`, never fails, needs no credentials."""

    def find_event(self, start: datetime, end: datetime) -> CalendarEvent | None:
        return None


class StaticCalendarProvider:
    """A provider backed by a list you supply. Useful for tests, and as the
    shortest possible worked example of the interface — fetch your events
    however you like, hand them to `best_event`, return the winner."""

    def __init__(self, events: list[CalendarEvent], *, max_event_hours: int = 5) -> None:
        self._events = list(events)
        self._max_event_hours = max_event_hours

    def find_event(self, start: datetime, end: datetime) -> CalendarEvent | None:
        return best_event(self._events, start, end, max_event_hours=self._max_event_hours)


def overlap_seconds(
    a: tuple[datetime, datetime],
    b: tuple[datetime, datetime],
) -> float:
    latest_start = max(a[0], b[0])
    earliest_end = min(a[1], b[1])
    return max(0.0, (earliest_end - latest_start).total_seconds())


def query_window(
    start: datetime,
    end: datetime,
    *,
    padding_minutes: int = 60,
) -> tuple[datetime, datetime]:
    """Widen a recording's window before asking the calendar for events.

    People join a 09:00 meeting at 09:04 and leave at 09:52. Querying the exact
    recording window finds nothing for a call that started late.
    """
    pad = timedelta(minutes=padding_minutes)
    return start - pad, end + pad


def still_on(event: CalendarEvent) -> bool:
    """Is this meeting actually happening, as far as the invite can tell?

    No when you declined it, and no when every other guest declined. A declined
    meeting still sits on the calendar at the same time, so without this a call
    you took in that slot is filed under the name of the meeting you skipped.
    A guest who has not answered, or said maybe, still counts as coming: most
    guests never reply. An event with no guest list at all is yours alone and
    is kept.
    """
    if any(a.is_self and a.declined for a in event.attendees):
        return False
    others = [a for a in event.attendees if not a.is_self]
    return not others or not all(a.declined for a in others)


def best_event(
    events: list[CalendarEvent],
    start: datetime,
    end: datetime,
    *,
    max_event_hours: int = 5,
    preferred_calendar_id: str = "",
) -> CalendarEvent | None:
    """The event that best fits this recording, or `None`.

    Four rules, in order of how much damage each one prevents:

    1. **Anything longer than `max_event_hours` is skipped.** A multi-day
       all-day entry overlaps a 71-minute recording by the whole 71 minutes and
       beats the real meeting, which only overlapped by 57. The note then
       carries the wrong title and gets filed in the wrong folder. Calendar
       APIs often normalise all-day entries into ordinary timed events, so a
       "is it all-day" flag does not catch this. A duration cap does.

    2. **A declined meeting is skipped** (`still_on`).

    3. **An event that has not started yet cannot be the one being recorded.**
       The note is created at detection time, which looks forward an hour — so
       the 11:30 meeting overlapped that forward window by 1800 seconds and beat
       the 11:00 one actually running, which overlapped by 1740. The note was
       written under the next meeting's name while the current one was still
       going. "Started" allows `START_GRACE`, because the recording often
       begins a few seconds before the hour.

    4. **Then the best fit, not the most overlap.** Fit is overlap divided by
       the span the recording and the event cover together. A recording that
       began 12 seconds before a 30-minute call also overlapped a working block
       of several hours that began at the same time; neither had "started", raw
       overlap preferred the block (about 39 minutes against 30) and the call
       was filed under the block's name. By fit the call wins by a mile. The
       preferred calendar breaks an exact tie.
    """
    recording = (start, end)
    best: CalendarEvent | None = None
    best_key: tuple[bool, float, bool] = (False, 0.0, False)

    for event in events:
        window = (event.start, event.end)
        if (window[1] - window[0]).total_seconds() / 3600 > max_event_hours:
            continue
        if not still_on(event):
            continue
        overlap = overlap_seconds(recording, window)
        if overlap <= 0:
            continue
        union = (max(recording[1], window[1]) - min(recording[0], window[0])).total_seconds()
        key = (
            window[0] <= recording[0] + START_GRACE,
            overlap / union if union > 0 else 0.0,
            bool(preferred_calendar_id) and event.calendar_id == preferred_calendar_id,
        )
        if best is None or key > best_key:
            best, best_key = event, key

    return best


def attendees_of(event: CalendarEvent | None) -> list[str]:
    """Labels of the people actually expected in the room.

    Filters declines only, never requires an acceptance. "No RSVP yet" is the
    normal state for most invitees — on one real event, 4 of 14 attendees,
    including the organiser — and they all turned up. Requiring an acceptance
    would silently delete real attendees from the note. Only an explicit
    decline is a confirmed absence.
    """
    if event is None:
        return []
    return [a.label for a in event.attendees if not a.declined]
