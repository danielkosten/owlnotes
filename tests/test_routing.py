from __future__ import annotations

from datetime import datetime

from owlnotes import routing
from owlnotes.calendar import CalendarEvent

START = datetime(2026, 1, 14, 16, 8)
ZOOM = frozenset({"us.zoom.xos"})
SLACK = frozenset({"com.tinyspeck.slackmacgap"})


def test_safe_filename_strips_path_separators():
    assert routing.safe_filename("Q1/Q2: plan #3") == "Q1 Q2 plan 3"


def test_safe_filename_never_returns_empty():
    assert routing.safe_filename("///") == "Meeting"


def test_title_prefers_the_calendar_summary(settings, event):
    assert routing.title_for(event, START, ZOOM, settings) == "Roadmap review"


def test_title_falls_back_to_the_source_app(settings):
    assert routing.title_for(None, START, ZOOM, settings) == "Zoom call 16.08"


def test_title_uses_a_suggested_title_when_nothing_matched(settings):
    got = routing.title_for(None, START, ZOOM, settings, title_override="Budget handover")
    assert got == "Budget handover"


def test_a_real_event_beats_a_suggested_title(settings, event):
    got = routing.title_for(event, START, ZOOM, settings, title_override="Budget handover")
    assert got == "Roadmap review"


def test_title_with_nothing_known_is_the_clock(settings):
    assert routing.title_for(None, START, frozenset(), settings) == "Meeting 16.08"


def test_app_label_dedupes_and_sorts(settings):
    apps = frozenset({"com.microsoft.teams", "com.microsoft.teams2", "us.zoom.xos"})
    assert routing.app_label(apps, settings) == "Teams + Zoom"


def test_folder_follows_the_matched_calendar(settings, event):
    assert routing.folder_for(event, frozenset(), settings) == "work"


def test_folder_falls_back_to_the_source_app(settings):
    settings.folder_by_app = {"com.tinyspeck.slackmacgap": "work"}
    assert routing.folder_for(None, SLACK, settings) == "work"


def test_a_matched_event_beats_the_source_app_guess(settings, event):
    settings.folder_by_app = {"us.zoom.xos": "personal"}
    assert routing.folder_for(event, ZOOM, settings) == "work"


def test_folder_defaults_when_nothing_is_known(settings):
    assert routing.folder_for(None, ZOOM, settings) == "meetings"


def test_relative_path_shape(settings, event):
    assert routing.note_relative_path(event, START, ZOOM, settings) == (
        "work/2026-01-14 - Roadmap review.md"
    )


def test_transcript_and_json_paths_sit_beside_the_note():
    note_path = "work/2026-01-14 - Roadmap review.md"
    assert routing.transcript_relative_path(note_path) == (
        "work/transcripts/2026-01-14 - Roadmap review (transcript).md"
    )
    assert routing.json_relative_path(note_path) == (
        "work/transcripts/2026-01-14 - Roadmap review.json"
    )


def test_excluded_title_matches_case_insensitively(settings):
    settings.exclude_titles = ["daily standup"]
    event = CalendarEvent(summary="Team Daily Standup", start=START, end=START)
    assert routing.excluded_title(event, settings) == "daily standup"


def test_nothing_is_excluded_without_an_event(settings):
    settings.exclude_titles = ["standup"]
    assert routing.excluded_title(None, settings) is None
