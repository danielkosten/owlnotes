from __future__ import annotations

import threading
from datetime import datetime, timedelta

from unmumble.types import Segment

from owlnotes import live_note, note
from owlnotes.calendar import CalendarEvent
from owlnotes.daemon import Daemon, FinishWorker
from owlnotes.summariser import Summary

START = datetime(2026, 1, 14, 16, 8)
END = START + timedelta(minutes=45)
ZOOM = frozenset({"us.zoom.xos"})

SEGMENTS = [
    Segment(
        start="00:00:01", end="00:00:04", speaker="Me", text="Shall we start?", source="microphone"
    ),
    Segment(start="00:00:05", end="00:00:08", speaker="Them", text="Go ahead.", source="system"),
]


class FakeRecording:
    """Enough of `unmumble.record.Recording` for the write half of finish."""

    def __init__(self, started_at=START, apps=ZOOM, note_path=None):
        self.started_at = started_at
        self.apps = apps
        self.note_path = note_path


class ExplodingCalendar:
    def find_event(self, start, end):
        raise RuntimeError("the calendar is down")


class ExplodingSummariser:
    def summarise(self, transcript):
        raise RuntimeError("the model is down")


class FixedSummariser:
    def __init__(self, summary):
        self._summary = summary

    def summarise(self, transcript):
        return self._summary


def test_a_broken_calendar_degrades_to_no_event(settings):
    daemon = Daemon(settings, calendar=ExplodingCalendar())
    assert daemon.find_event(START, END) is None


def test_a_broken_summariser_degrades_to_an_empty_summary(settings):
    daemon = Daemon(settings, summariser=ExplodingSummariser())
    assert daemon.summarise("transcript").empty


def test_a_note_is_written_with_no_calendar_and_no_summariser(settings):
    daemon = Daemon(settings)
    relative = daemon._write(
        FakeRecording(),
        END,
        event=None,
        segments=SEGMENTS,
        language="en",
        stereo=True,
    )
    assert relative == "meetings/2026-01-14 - Zoom call 16.08.md"
    text = (settings.notes_dir / relative).read_text()
    assert "Shall we start?" not in text  # the transcript lives in its own file
    assert "[[2026-01-14 - Zoom call 16.08 (transcript)]]" in text


def test_a_matched_event_names_and_files_the_note(settings, event):
    daemon = Daemon(settings)
    relative = daemon._write(
        FakeRecording(),
        END,
        event=event,
        segments=SEGMENTS,
        language="en",
        stereo=True,
    )
    assert relative == "work/2026-01-14 - Roadmap review.md"


def test_a_suggested_title_is_used_only_when_nothing_matched(settings, event):
    daemon = Daemon(
        settings, summariser=FixedSummariser(Summary(suggested_title="Budget handover"))
    )
    unmatched = daemon._write(
        FakeRecording(), END, event=None, segments=SEGMENTS, language="en", stereo=True
    )
    matched = daemon._write(
        FakeRecording(), END, event=event, segments=SEGMENTS, language="en", stereo=True
    )
    assert unmatched == "meetings/2026-01-14 - Budget handover.md"
    assert matched == "work/2026-01-14 - Roadmap review.md"


def test_guessed_participants_are_dropped_when_a_calendar_matched(settings, event):
    daemon = Daemon(settings, summariser=FixedSummariser(Summary(participants=["Alder Quinn"])))
    relative = daemon._write(
        FakeRecording(), END, event=event, segments=SEGMENTS, language="en", stereo=True
    )
    frontmatter, body = note.parse_frontmatter((settings.notes_dir / relative).read_text())
    assert frontmatter["participants_guess"] is None
    assert "unverified" not in body


def test_the_finished_note_lands_on_the_shell_it_owns(settings):
    """A finish-time calendar lookup can disagree with the one from an hour
    ago. The note you typed into is the one that gets finished."""
    daemon = Daemon(settings)
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    path = settings.notes_dir / shell.relative_path
    path.write_text(path.read_text() + "- they want it by March\n")

    later_event = CalendarEvent(
        summary="Something else entirely", start=START, end=END, calendar_id="cal-a"
    )
    relative = daemon._write(
        FakeRecording(note_path=shell.relative_path),
        END,
        event=later_event,
        segments=SEGMENTS,
        language="en",
        stereo=True,
    )
    assert relative == shell.relative_path
    body = (settings.notes_dir / relative).read_text()
    assert "- they want it by March" in body
    frontmatter, _ = note.parse_frontmatter(body)
    assert frontmatter["note_state"] == note.STATE_FINAL


def test_the_source_app_is_recorded_even_when_a_calendar_matched(settings, event):
    daemon = Daemon(settings)
    relative = daemon._write(
        FakeRecording(), END, event=event, segments=SEGMENTS, language="en", stereo=True
    )
    frontmatter, _ = note.parse_frontmatter((settings.notes_dir / relative).read_text())
    assert frontmatter["source_app"] == "Zoom"


def test_the_finish_worker_runs_everything_in_order():
    seen: list[int] = []
    worker = FinishWorker(seen.append)
    for i in range(5):
        worker.submit(i)
    worker.drain(timeout=5)
    assert seen == [0, 1, 2, 3, 4]


def test_one_failing_finish_does_not_kill_the_worker():
    seen: list[int] = []

    def finish(item):
        if item == 1:
            raise RuntimeError("bad meeting")
        seen.append(item)

    worker = FinishWorker(finish)
    for i in range(4):
        worker.submit(i)
    worker.drain(timeout=5)
    assert seen == [0, 2, 3]


def test_drain_gives_up_rather_than_hanging_forever():
    blocked = threading.Event()
    worker = FinishWorker(lambda _: blocked.wait(timeout=10))
    worker.submit(object())
    worker.drain(timeout=0.2)  # returns, loudly, instead of blocking
    blocked.set()


def test_settings_reach_unmumble(settings, tmp_path):
    from unmumble.settings import SETTINGS as U

    before = U.whisper_model
    try:
        settings.whisper_model = tmp_path / "some-model.bin"
        settings.meeting_bundle_ids = frozenset({"com.example.videocall"})
        settings.apply_to_unmumble()
        assert U.whisper_model == tmp_path / "some-model.bin"
        assert U.meeting_bundle_ids == frozenset({"com.example.videocall"})
    finally:
        U.whisper_model = before
