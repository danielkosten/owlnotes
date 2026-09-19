"""Calendar matching, as an interface you can leave unimplemented.

owlnotes never talks to a calendar itself. It asks a `CalendarProvider` for the
events around a recording and picks the one that best fits. Ship nothing and
you get `NullCalendarProvider`: every recording is named after its source app
and its start time, which is a perfectly usable note.

What a calendar buys you, when you wire one up:

- a real title instead of "Zoom call 14:03"
- the attendee list, as fact rather than as a guess
- a folder to file the note in, per calendar

Two rules in `best_event` are worth more than they look, because both are
incidents rather than theory. Read them before writing your own matcher.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Attendee:
    email: str = ""
    display_name: str = ""
    declined: bool = False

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


def best_event(
    events: list[CalendarEvent],
    start: datetime,
    end: datetime,
    *,
    max_event_hours: int = 5,
    preferred_calendar_id: str = "",
) -> CalendarEvent | None:
    """The event that best fits this recording, or `None`.

    Three rules, in order of how much damage each one prevents:

    1. **Anything longer than `max_event_hours` is skipped.** A multi-day
       all-day entry overlaps a 71-minute recording by the whole 71 minutes and
       beats the real meeting, which only overlapped by 57. The note then
       carries the wrong title and gets filed in the wrong folder. Calendar
       APIs often normalise all-day entries into ordinary timed events, so a
       "is it all-day" flag does not catch this. A duration cap does.

    2. **An event that has not started yet cannot be the one being recorded.**
       The note is created at detection time, which looks forward an hour — so
       the 11:30 meeting overlapped that forward window by 1800 seconds and beat
       the 11:00 one actually running, which overlapped by 1740. The note was
       written under the next meeting's name while the current one was still
       going.

    3. Then most overlap, then the preferred calendar as a tie-break.
    """
    recording = (start, end)
    best: CalendarEvent | None = None
    best_key: tuple[bool, float, bool] = (False, 0.0, False)

    for event in events:
        window = (event.start, event.end)
        if (window[1] - window[0]).total_seconds() / 3600 > max_event_hours:
            continue
        overlap = overlap_seconds(recording, window)
        if overlap <= 0:
            continue
        key = (
            window[0] <= recording[0],
            overlap,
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
