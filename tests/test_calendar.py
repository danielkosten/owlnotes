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
    still_on,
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
            Attendee(email="nobody@localhost"),
            Attendee(display_name="Cass Orrell", declined=True),
        ],
    )
    assert attendees_of(event) == ["Alder Quinn", "nobody@localhost"]


def test_attendees_of_no_event_is_empty():
    assert attendees_of(None) == []


def test_the_call_beats_a_working_block_when_recording_starts_a_little_early():
    """Recording began 12 seconds before a 30-minute call. A four-hour block
    starting at the same time overlapped more (2347 s against 1800), and since
    neither had started yet, raw overlap filed the call under the block."""
    start = START - timedelta(seconds=12)
    end = start + timedelta(seconds=2359)
    block = _event("Focus block", 0, 240, calendar_id="cal-b")
    call = _event("Supplier call", 0, 30)
    assert overlap_seconds((start, end), (block.start, block.end)) == 2347
    assert best_event([block, call], start, end).summary == "Supplier call"


def test_an_event_starting_within_the_grace_counts_as_started():
    running = _event("Earlier", -30, 1)
    starting = _event("Starting now", 4, 60)
    window_end = START + timedelta(minutes=60)
    assert best_event([running, starting], START, window_end).summary == "Starting now"


def test_an_event_past_the_grace_still_has_not_started():
    running = _event("Now", 0, 29)
    later = _event("Later", 6, 66)
    window_end = START + timedelta(minutes=60)
    assert best_event([running, later], START, window_end).summary == "Now"


def _with(summary, attendees):
    return CalendarEvent(summary=summary, start=START, end=END, attendees=attendees)


def test_a_meeting_you_declined_is_never_matched():
    declined = _with(
        "Weekly sync",
        [Attendee(display_name="Me", declined=True, is_self=True), Attendee(display_name="Ash")],
    )
    assert best_event([declined], START, END) is None


def test_a_meeting_every_other_guest_declined_is_never_matched():
    empty = _with(
        "Weekly sync",
        [
            Attendee(display_name="Me", is_self=True),
            Attendee(display_name="Ash", declined=True),
            Attendee(display_name="Birch", declined=True),
        ],
    )
    assert best_event([empty], START, END) is None


def test_a_declined_meeting_gives_way_to_the_call_in_its_slot():
    declined = _with("Skipped", [Attendee(display_name="Me", declined=True, is_self=True)])
    taken = _event("Taken instead", 5, 45)
    assert best_event([declined, taken], START, END).summary == "Taken instead"


def test_unanswered_guests_and_no_guest_list_both_count_as_on():
    assert still_on(_with("Solo", []))
    assert still_on(
        _with("No replies", [Attendee(display_name="Ash"), Attendee(display_name="Birch")])
    )
    assert still_on(
        _with(
            "One left",
            [
                Attendee(display_name="Ash", declined=True),
                Attendee(display_name="Birch"),
            ],
        )
    )
