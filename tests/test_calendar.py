from __future__ import annotations

from datetime import datetime, timedelta

from owlnotes.calendar import (
    Attendee,
    CalendarEvent,
    CalendarProvider,
    NullCalendarProvider,
    StaticCalendarProvider,
    attendees_of,
    best_event,
    overlap_seconds,
    query_window,
)

START = datetime(2026, 1, 14, 10, 0)
END = datetime(2026, 1, 14, 10, 45)


def _event(summary, start_min, end_min, calendar_id="cal-a"):
    return CalendarEvent(
        summary=summary,
        start=START + timedelta(minutes=start_min),
        end=START + timedelta(minutes=end_min),
        calendar_id=calendar_id,
    )


def test_null_provider_satisfies_the_protocol():
    assert isinstance(NullCalendarProvider(), CalendarProvider)
    assert NullCalendarProvider().find_event(START, END) is None


def test_static_provider_satisfies_the_protocol():
    assert isinstance(StaticCalendarProvider([]), CalendarProvider)


def test_best_event_picks_the_most_overlap():
    events = [_event("Brief touch", 30, 40), _event("Roadmap review", 0, 45)]
    assert best_event(events, START, END).summary == "Roadmap review"


def test_a_day_block_never_wins_however_much_it_overlaps():
    """The festival incident: a multi-day entry overlaps a recording by the
    recording's whole length and beats the real, shorter meeting."""
    day_block = CalendarEvent(
        summary="Four day festival",
        start=START - timedelta(days=1),
        end=START + timedelta(days=3),
        calendar_id="cal-b",
    )
    real = _event("Roadmap review", 2, 40)
    assert best_event([day_block, real], START, END).summary == "Roadmap review"


def test_a_day_block_alone_still_loses():
    day_block = CalendarEvent(
        summary="Holiday", start=START - timedelta(days=1), end=START + timedelta(days=3)
    )
    assert best_event([day_block], START, END) is None


def test_an_event_that_has_not_started_cannot_be_the_one_recording():
    """The detection-time lookup reaches forward an hour, so the NEXT meeting
    can out-overlap the one actually running."""
    running = _event("Now", 0, 29)
    next_up = _event("Next", 30, 90)
    window_end = START + timedelta(minutes=60)
    assert best_event([running, next_up], START, window_end).summary == "Now"


def test_preferred_calendar_breaks_an_exact_tie():
    a = _event("On the other calendar", 0, 45, calendar_id="cal-b")
    b = _event("On the preferred one", 0, 45, calendar_id="cal-a")
    won = best_event([a, b], START, END, preferred_calendar_id="cal-a")
    assert won.summary == "On the preferred one"


def test_no_overlap_means_no_match():
    assert best_event([_event("Elsewhere", 300, 340)], START, END) is None


def test_overlap_seconds_is_zero_for_disjoint_windows():
    a = (START, END)
    b = (END + timedelta(minutes=1), END + timedelta(minutes=5))
    assert overlap_seconds(a, b) == 0.0


def test_query_window_pads_both_sides():
    lo, hi = query_window(START, END, padding_minutes=30)
    assert lo == START - timedelta(minutes=30)
    assert hi == END + timedelta(minutes=30)


def test_attendees_keeps_no_rsvp_and_drops_only_declines():
    event = CalendarEvent(
        summary="x",
        start=START,
        end=END,
        attendees=[
            Attendee(display_name="Alder Quinn"),
            Attendee(email="nobody@example.invalid"),
            Attendee(display_name="Cass Orrell", declined=True),
        ],
    )
    assert attendees_of(event) == ["Alder Quinn", "nobody@example.invalid"]


def test_attendees_of_no_event_is_empty():
    assert attendees_of(None) == []
