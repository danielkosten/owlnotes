from __future__ import annotations

import threading
from datetime import datetime, timedelta

from unmumble.types import Segment

from owlnotes import daemon as daemon_mod
from owlnotes import live_note, note
from owlnotes.calendar import CalendarEvent
from owlnotes.daemon import PENDING_SUMMARY_LINE, Daemon, FinishWorker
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

    def __init__(self, started_at=START, apps=ZOOM, note_path=None, event_matched=True):
        self.started_at = started_at
        self.apps = apps
        self.note_path = note_path
        self.event_matched = event_matched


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


def test_the_finished_note_lands_on_the_shell_it_owns(settings, event):
    """A finish-time calendar lookup can disagree with the one from an hour
    ago. The note you typed into is the one that gets finished."""
    daemon = Daemon(settings)
    shell = live_note.create(settings.notes_dir, event, START, ZOOM, settings)
    path = settings.notes_dir / shell.relative_path
    path.write_text(path.read_text() + "- they want it by March\n")

    later_event = CalendarEvent(
        summary="Something else entirely", start=START, end=END, calendar_id="cal-a"
    )
    relative = daemon._write(
        FakeRecording(note_path=shell.relative_path, event_matched=True),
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


# -- no match at the start, a match at the end ---------------------------


def test_a_match_at_the_end_beats_no_match_at_the_start(settings, event):
    """The calendar timed out just as the call began, so the shell was named
    after the app. The lookup at the end found the meeting: its own name wins,
    the typed notes move with it, and the stray shell goes."""
    daemon = Daemon(settings)
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    stray = settings.notes_dir / shell.relative_path
    stray.write_text(stray.read_text() + "- they want it by March\n")

    relative = daemon._write(
        FakeRecording(note_path=shell.relative_path, event_matched=False),
        END,
        event=event,
        segments=SEGMENTS,
        language="en",
        stereo=True,
    )
    assert relative == "work/2026-01-14 - Roadmap review.md"
    assert "- they want it by March" in (settings.notes_dir / relative).read_text()
    assert not stray.exists()


def test_no_match_at_either_end_keeps_the_shell(settings):
    daemon = Daemon(settings)
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    relative = daemon._write(
        FakeRecording(note_path=shell.relative_path, event_matched=False),
        END,
        event=None,
        segments=SEGMENTS,
        language="en",
        stereo=True,
    )
    assert relative == shell.relative_path


def test_whether_the_start_matched_travels_with_a_restart(settings, monkeypatch):
    monkeypatch.setattr(daemon_mod.record, "start", lambda: FakeRecording(note_path=None))
    previous = FakeRecording(note_path="meetings/x.md", event_matched=False)
    nxt = Daemon._carry_forward(previous)
    assert nxt.note_path == "meetings/x.md"
    assert nxt.event_matched is False


# -- the transcript does not wait for the summary ------------------------


class PeekingSummariser:
    """Looks at the note on disk while 'thinking', and types into it."""

    def __init__(self, settings, relative, summary):
        self.settings, self.relative, self.summary = settings, relative, summary
        self.seen = None

    def summarise(self, transcript):
        path = self.settings.notes_dir / self.relative
        self.seen = path.read_text() if path.exists() else None
        if self.seen is not None:
            path.write_text(self.seen.replace("## Notes\n", "## Notes\n\n- typed while waiting\n"))
        return self.summary


def test_a_matched_note_is_readable_before_the_summary_lands(settings, event):
    relative = "work/2026-01-14 - Roadmap review.md"
    summary = Summary(decisions=["Renew for one year."])
    peek = PeekingSummariser(settings, relative, summary)
    shell = live_note.create(settings.notes_dir, event, START, ZOOM, settings)
    path = settings.notes_dir / shell.relative_path
    path.write_text(path.read_text() + "- typed during the call\n")

    written = Daemon(settings, summariser=peek)._write(
        FakeRecording(note_path=shell.relative_path),
        END,
        event=event,
        segments=SEGMENTS,
        language="en",
        stereo=True,
    )
    assert written == relative
    assert PENDING_SUMMARY_LINE in peek.seen
    assert "(transcript)]]" in peek.seen
    final = (settings.notes_dir / written).read_text()
    assert PENDING_SUMMARY_LINE not in final
    assert "Renew for one year." in final
    assert "- typed during the call" in final
    assert "- typed while waiting" in final


def test_an_unmatched_note_without_a_shell_waits_for_its_title(settings):
    """A suggested title can still rename it, so nothing is written early."""
    peek = PeekingSummariser(
        settings, "meetings/2026-01-14 - Zoom call 16.08.md", Summary(suggested_title="Budget")
    )
    written = Daemon(settings, summariser=peek)._write(
        FakeRecording(), END, event=None, segments=SEGMENTS, language="en", stereo=True
    )
    assert peek.seen is None
    assert written == "meetings/2026-01-14 - Budget.md"


# -- a thrown-away recording takes its empty shell with it ---------------


def _short_recording(settings, monkeypatch, tmp_path, *, note_path):
    monkeypatch.setattr(daemon_mod.record, "stop", lambda r: r)
    monkeypatch.setattr(daemon_mod.record, "probe_seconds", lambda p: 20.0)
    monkeypatch.setattr(daemon_mod.record, "discard", lambda r: None)
    recording = FakeRecording(
        started_at=datetime.now() - timedelta(seconds=20), note_path=note_path
    )
    recording.system_path = tmp_path / "a-system.wav"
    recording.mic_path = tmp_path / "a-mic.wav"
    return recording


def test_a_discarded_recording_removes_its_untouched_shell(settings, monkeypatch, tmp_path):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    recording = _short_recording(settings, monkeypatch, tmp_path, note_path=shell.relative_path)
    assert Daemon(settings).finish(recording) is None
    assert not (settings.notes_dir / shell.relative_path).exists()


def test_a_discarded_recording_keeps_a_shell_you_typed_in(settings, monkeypatch, tmp_path):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    path = settings.notes_dir / shell.relative_path
    path.write_text(path.read_text() + "- remember to call back\n")
    recording = _short_recording(settings, monkeypatch, tmp_path, note_path=shell.relative_path)
    Daemon(settings).finish(recording)
    assert path.exists()


def test_a_discard_never_removes_the_shell_of_the_recording_in_progress(
    settings, monkeypatch, tmp_path
):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    recording = _short_recording(settings, monkeypatch, tmp_path, note_path=shell.relative_path)
    daemon = Daemon(settings)
    daemon._live_note_path = shell.relative_path  # a new recording picked it up again
    daemon.finish(recording)
    assert (settings.notes_dir / shell.relative_path).exists()


# -- an unreadable corrections or glossary file is said out loud ---------


def test_an_unreadable_table_puts_a_warning_on_the_note(settings, event, tmp_path):
    unreadable = tmp_path / "corrections.md"
    unreadable.mkdir()  # exists, but reading it fails
    settings.corrections_path = unreadable
    settings.glossary_path = tmp_path / "not-there.md"
    daemon = Daemon(settings)
    banner = daemon._unreadable_tables_banner()
    assert "`corrections.md`" in banner
    assert "not-there.md" not in banner

    relative = daemon._write(
        FakeRecording(),
        END,
        event=event,
        segments=SEGMENTS,
        language="en",
        stereo=True,
        banner=banner,
    )
    assert "may be misheard" in (settings.notes_dir / relative).read_text()


def test_readable_or_absent_tables_add_no_warning(settings, tmp_path):
    readable = tmp_path / "glossary.md"
    readable.write_text("| term |\n|---|\n| Owlnotes |\n")
    settings.glossary_path = readable
    settings.corrections_path = tmp_path / "missing.md"
    assert Daemon(settings)._unreadable_tables_banner() == ""


def test_the_stray_shell_goes_as_soon_as_its_notes_have_moved(settings, event):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    stray = settings.notes_dir / shell.relative_path
    stray.write_text(stray.read_text() + "- typed at the start\n")
    relative = "work/2026-01-14 - Roadmap review.md"
    peek = PeekingSummariser(settings, relative, Summary(decisions=["Renew."]))
    seen_stray = []
    original = peek.summarise
    peek.summarise = lambda t: (seen_stray.append(stray.exists()), original(t))[1]

    written = Daemon(settings, summariser=peek)._write(
        FakeRecording(note_path=shell.relative_path, event_matched=False),
        END,
        event=event,
        segments=SEGMENTS,
        language="en",
        stereo=True,
    )
    assert written == relative
    assert seen_stray == [False]  # gone before the summary started
    assert "- typed at the start" in peek.seen
    assert "- typed at the start" in (settings.notes_dir / written).read_text()
