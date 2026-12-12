"""The loop: notice a call, record it, transcribe it, write a note.

    poll the microphone holders ──> a meeting app has the mic ──> start recording
                                                                        │
                                  the mic goes quiet for a while ────────┘
                                                                        ▼
            merge two tracks -> unmumble -> optional summariser -> a markdown note

Long-running rather than scheduled. A job that woke every few minutes would
miss the start of every meeting, and the start is where people say what the
meeting is about.

Detection, recording, merging, transcription, corrections and the quality gates
all belong to unmumble. This module contains no audio code at all — it decides
*when* to call unmumble and *what to do with the result*, which is the entire
job of the top layer.

Four things in here were each bought with a lost recording, and are marked in
the code:

- a single-instance lock, because startup is destructive
- carrying the note path forward across a recorder restart and a rollover
- checking every tick that the recorder is both alive and actually growing
- draining queued work before exiting
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import queue
import signal
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from types import FrameType

from unmumble import corrections, detect, quality_gates, record, transcribe
from unmumble.types import Segment

from . import live_note, note, routing
from .calendar import CalendarEvent, CalendarProvider, NullCalendarProvider, query_window
from .settings import Settings
from .summariser import (
    NullSummariser,
    Summariser,
    Summary,
    participants_line,
    render_sections,
)

_log = logging.getLogger(__name__)

# How many times a recorder may die inside ONE meeting before owlnotes stops
# trying. Without a cap, a recorder that fails on every launch (a revoked
# permission, a broken build) spawns one per tick forever.
MAX_RECORDER_RESTARTS = 3
FINISH_DRAIN_TIMEOUT_SECONDS = 600

# Sits at the top of a note between the transcript landing and the summary
# replacing it. See `Daemon._write`.
PENDING_SUMMARY_LINE = "> The summary is still being written. This note updates itself."

# How far past a meeting's start the detection-time calendar lookup reaches. A
# generous overestimate — the real duration is unknown at this point, and the
# lookup is repeated for real once the meeting has actually ended.
_LOOKAHEAD = timedelta(minutes=60)


class AlreadyRunning(RuntimeError):
    """Another owlnotes daemon holds the lock."""


@contextlib.contextmanager
def single_instance(lock_path: Path) -> Iterator[None]:
    """Hold an exclusive lock for the daemon's whole life, or refuse to run.

    Startup is destructive by design: `record.sweep_orphans()` stops every
    recorder it finds and quarantines the audio, because a recorder still alive
    when the daemon starts can only be the orphan of a dead one. That reasoning
    is true for exactly one daemon. A second one started by accident sweeps the
    recorder of the meeting currently in progress — which is a 110-minute
    recording deleted before anyone ever read it.

    `flock` rather than a PID file: the kernel drops it when the process dies,
    so a crash leaves nothing stale behind to block the next start.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("w")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise AlreadyRunning(f"another daemon already holds {lock_path}") from e
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class FinishWorker:
    """Runs the finish pipeline on one background thread, in submission order.

    Whisper takes minutes on a long recording. Running it on the poll thread
    means detection goes blind for those minutes — long enough to miss the next
    meeting entirely. One worker thread, one FIFO queue: the poll loop never
    waits, and two finishes can still never race on the same note file.

    One bad meeting must not kill the thread. The next queued recording matters
    more than this traceback.
    """

    def __init__(self, finish) -> None:
        self._finish = finish
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="owlnotes-finish", daemon=True)
        self._thread.start()

    def submit(self, recording: record.Recording) -> None:
        self._queue.put(recording)

    def _run(self) -> None:
        while True:
            recording = self._queue.get()
            try:
                self._finish(recording)
            except Exception:
                _log.exception("finish: failed to process a recording")
            finally:
                self._queue.task_done()

    def drain(self, timeout: float) -> None:
        """Block until everything submitted is finished, or give up loudly.

        A recording queued but never finished when the process exits is lost
        outright — the audio is already gone. Bounded so a wedged finish cannot
        hang a service manager's stop forever.
        """
        done = threading.Event()
        threading.Thread(target=lambda: (self._queue.join(), done.set()), daemon=True).start()
        if not done.wait(timeout=timeout):
            _log.error("finish: drain timed out with recordings still queued — exiting anyway")


class Daemon:
    """Everything owlnotes does, assembled from the pieces you configured."""

    def __init__(
        self,
        settings: Settings,
        *,
        calendar: CalendarProvider | None = None,
        summariser: Summariser | None = None,
    ) -> None:
        self.settings = settings
        self.calendar = calendar or NullCalendarProvider()
        if summariser is None:
            from .summariser import build

            summariser = build(
                settings.summariser_engines,
                timeout_seconds=settings.summariser_timeout_seconds,
                race=settings.summariser_race,
            )
        self.summariser = summariser
        self._stopping = False
        # The note of the recording in progress, set by the poll loop and read
        # by the finish thread. One reference swap, so no lock.
        self._live_note_path: str | None = None

    # -- calendar, wrapped so it can never cost a recording ----------------

    def find_event(self, start: datetime, end: datetime) -> CalendarEvent | None:
        """Ask the provider, and treat every failure as "no event".

        A calendar that is down, rate-limited or misconfigured must degrade to
        a timestamped note, never to a lost meeting. This is the only call site
        for the provider, so that guarantee holds for any provider anyone
        writes.
        """
        window = query_window(
            start, end, padding_minutes=self.settings.event_window_padding_minutes
        )
        try:
            return self.calendar.find_event(*window)
        except Exception:  # noqa: BLE001 — a title is never worth a recording
            _log.warning("calendar: lookup failed — the note will use its fallback name")
            return None

    def summarise(self, transcript: str) -> Summary:
        try:
            return self.summariser.summarise(transcript)
        except Exception:  # noqa: BLE001 — a summary is never worth a recording
            _log.warning("summariser: failed — writing the note without a summary")
            return Summary()

    # -- the finish pipeline ----------------------------------------------

    def finish(self, recording: record.Recording) -> str | None:
        """Stop, merge, transcribe, summarise, write. The note path, or `None`.

        Every early return here keeps the raw audio rather than deleting it.
        Audio is the only unrecoverable artefact in the chain; everything
        downstream of it can be re-run.
        """
        record.stop(recording)
        ended_at = datetime.now()
        wall_clock = (ended_at - recording.started_at).total_seconds()
        duration = max(
            record.probe_seconds(recording.system_path),
            record.probe_seconds(recording.mic_path),
        )

        if duration < self.settings.min_meeting_seconds:
            if wall_clock >= self.settings.min_meeting_seconds:
                # A full-length meeting with seconds of audio means the
                # recorder died, not that the meeting was short. Loud, and the
                # audio is kept.
                _log.error(
                    "recorder produced %.0fs of audio for a %.0fs meeting — keeping the raw audio",
                    duration,
                    wall_clock,
                )
                return None
            _log.info("discarding a %.0fs recording, below the minimum", duration)
            record.discard(recording)
            self._drop_untouched_shell(recording)
            return None

        merged_path = recording.system_path.with_name(
            recording.system_path.name.replace("-system.wav", "-merged.wav")
        )
        try:
            merged_path, stereo = record.merge_to_stereo(
                recording, merged_path, wall_clock_seconds=wall_clock
            )
        except record.RecordError as e:
            _log.error("merge failed, keeping the raw audio: %s", e)
            return None

        event = self.find_event(recording.started_at, ended_at)
        language = self.settings.language_for_calendar(event.calendar_id if event else None)
        # Probed before whisper and the correction pass read these files, so
        # the banner describes what this run actually had to work with.
        banner = self._unreadable_tables_banner()

        try:
            raw_segments = transcribe.transcribe(
                merged_path,
                lang=language,
                diarize=stereo,
                mono_source=None if stereo else self._mono_source(recording),
            )
        except transcribe.TranscribeError as e:
            _log.error("transcription failed, keeping the raw audio: %s", e)
            return None

        segments, counts = corrections.apply(raw_segments)
        if counts:
            _log.info("corrections: %d fixes applied", sum(counts.values()))

        reason = quality_gates.garbage_reason(raw_segments, segments, counts)
        if reason is None:
            reason = quality_gates.no_speech_reason(segments)
        if reason is not None:
            _log.info("not writing a note — %s", reason)
            self._cleanup(recording, merged_path)
            self._drop_untouched_shell(recording)
            return None

        note_path = self._write(
            recording,
            ended_at,
            event=event,
            segments=segments,
            language=language,
            stereo=stereo,
            banner=banner,
        )
        self._cleanup(recording, merged_path)
        return note_path

    def _write(
        self,
        recording: record.Recording,
        ended_at: datetime,
        *,
        event: CalendarEvent | None,
        segments: list[Segment],
        language: str,
        stereo: bool,
        banner: str = "",
    ) -> str:
        settings = self.settings
        transcript_body = transcribe.render(segments)

        # The path the shell was created at is the source of truth for which
        # note this recording owns. A calendar lookup run again at finish time
        # can legitimately disagree with the one from an hour ago, and the
        # finished note must never land on a different file than the one you
        # have been typing into.
        #
        # One exception. When the lookup at the start found NO meeting and the
        # one now does, the shell was only ever named after the app and the
        # clock — usually because the calendar was slow or down just as the
        # call began. Then the meeting's own name wins, your typed notes move
        # with it, and the stray shell is removed. A match at the start still
        # always beats a different match at the end.
        shell_path = getattr(recording, "note_path", None)
        owns_shell = bool(shell_path) and live_note.is_shell(settings.notes_dir, shell_path)
        stray_shell: str | None = None
        if owns_shell and event is not None and not getattr(recording, "event_matched", True):
            _log.info("calendar now matches %r — leaving the start-time shell", event.summary)
            stray_shell, owns_shell = shell_path, False
        typed_notes = (
            live_note.notes_section(settings.notes_dir, shell_path)
            if owns_shell or stray_shell
            else ""
        )

        def destination(title_override: str | None) -> tuple[str, str]:
            if owns_shell:
                return shell_path, Path(shell_path).stem.split(" - ", 1)[-1]
            return (
                routing.note_relative_path(
                    event,
                    recording.started_at,
                    recording.apps,
                    settings,
                    title_override=title_override,
                ),
                routing.title_for(
                    event, recording.started_at, recording.apps, settings, title_override
                ),
            )

        def write(relative_path: str, title: str, **extra) -> str:
            return note.write_meeting_note(
                settings.notes_dir,
                relative_path,
                title=title,
                started_at=recording.started_at,
                ended_at=ended_at,
                event=event,
                language=language,
                speaker_labels=stereo,
                segments=segments,
                transcript_body=transcript_body,
                source_app=routing.app_label(recording.apps, settings),
                **extra,
            )

        def retire_stray_shell(written: str) -> None:
            # As soon as its typed notes live in the real note, so nothing more
            # gets typed into a file that is about to go.
            nonlocal stray_shell
            if (
                stray_shell is not None
                and stray_shell != written
                and live_note.is_shell(settings.notes_dir, stray_shell)
            ):
                with contextlib.suppress(OSError, ValueError):
                    note.resolve(settings.notes_dir, stray_shell).unlink()
                    _log.info("moved the start-time shell %s -> %s", stray_shell, written)
            stray_shell = None

        # The transcript does not wait for the summary. A summariser can take
        # minutes, and the transcript is the load-bearing half, so when the
        # note's path is already settled (a shell you own, or a calendar match
        # — a suggested title cannot move either) it is written now, marked
        # as pending, and rewritten once the summary is in.
        early_path: str | None = None
        if (owns_shell or event is not None) and not isinstance(self.summariser, NullSummariser):
            early_path, early_title = destination(None)
            pending = f"{banner}\n\n{PENDING_SUMMARY_LINE}" if banner else PENDING_SUMMARY_LINE
            write(early_path, early_title, notes_section=typed_notes, banner=pending)
            retire_stray_shell(early_path)

        summary = self.summarise(transcript_body)

        # A summariser's title and participants are SUGGESTIONS, and only
        # consulted when nothing on the calendar identified the meeting. A
        # matched event is fact and always wins.
        title_override = summary.suggested_title if event is None else None
        guessed = summary.participants if event is None else []
        relative_path, title = destination(title_override)
        if early_path is not None:
            # Re-read, so anything typed while the summary ran survives.
            typed_notes = live_note.notes_section(settings.notes_dir, early_path) or typed_notes

        written = write(
            relative_path,
            title,
            summary_sections=render_sections(summary),
            notes_section=typed_notes,
            participants_guess=guessed,
            participants_line=participants_line(guessed),
            banner=banner,
        )
        retire_stray_shell(written)
        return written

    def _drop_untouched_shell(self, recording: record.Recording) -> None:
        """A thrown-away recording takes its shell with it, unless you typed in
        it. Never the note of the recording in progress: a late discard of a
        short first attempt must not delete the shell a new recording of the
        same meeting has just picked up again."""
        path = getattr(recording, "note_path", None)
        if not path or path == self._live_note_path:
            return
        if live_note.remove_if_untouched(self.settings.notes_dir, path):
            _log.info("removed the empty shell %s with its recording", path)

    def _unreadable_tables_banner(self) -> str:
        """A warning for the top of the note when the corrections or glossary
        file exists but cannot be read. `""` when both read fine or are unset.

        unmumble degrades rather than raises on an unreadable table, which is
        right — a meeting beats a crash — but it made the failure invisible: a
        synced folder that offloaded its files to free disk failed every read,
        and notes were filed with names uncorrected and nothing on them saying
        so. A file that does not exist at all is not flagged; that is a
        configuration choice, not an outage, and `owlnotes doctor` is where to
        check paths.
        """
        unreadable: list[tuple[Path, Exception]] = []
        for path in (self.settings.corrections_path, self.settings.glossary_path):
            if path is None:
                continue
            try:
                path.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue
            except (OSError, UnicodeDecodeError) as e:
                unreadable.append((path, e))
        if not unreadable:
            return ""
        for path, e in unreadable:
            _log.error("could not read %s, writing the note without it: %s", path, e)
        names = ", ".join(f"`{path.name}`" for path, _ in unreadable)
        return (
            f"> [!warning] Could not read {names} while processing this meeting "
            f"({unreadable[0][1].__class__.__name__}), so names in this transcript were not "
            "checked against it and may be misheard."
        )

    @staticmethod
    def _mono_source(recording: record.Recording) -> str:
        """Which single track had audio, when only one did. Never a guess: the
        microphone track wins only if it actually holds content."""
        from unmumble.types import MIC_SOURCE, SYSTEM_SOURCE

        mic = recording.mic_path
        return MIC_SOURCE if mic.exists() and mic.stat().st_size > 1024 else SYSTEM_SOURCE

    def _cleanup(self, recording: record.Recording, merged_path: Path) -> None:
        """Retire the audio now the transcript is on disk.

        `record.discard` moves the tracks to unmumble's quarantine folder for a
        week rather than deleting them, so every guard in this file that could
        be wrong once is wrong for a week rather than forever.
        """
        if self.settings.keep_audio:
            return
        record.discard(recording)
        with contextlib.suppress(OSError):
            merged_path.unlink(missing_ok=True)

    # -- the poll loop -----------------------------------------------------

    def run(self, lock_path: Path | None = None) -> None:
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)
        lock_path = lock_path or (Path.home() / ".local" / "state" / "owlnotes" / "daemon.lock")
        try:
            lock = single_instance(lock_path)
            lock.__enter__()
        except AlreadyRunning as e:
            # Never sweep, never record, never touch the running daemon's audio.
            _log.error("refusing to start: %s", e)
            return
        try:
            self._run_locked()
        finally:
            lock.__exit__(None, None, None)

    def _handle_signal(self, signum: int, _frame: FrameType | None) -> None:
        _log.info("signal %d — finishing the current meeting, then exiting", signum)
        self._stopping = True

    def _run_locked(self) -> None:
        self.settings.apply_to_unmumble()

        # A recorder still writing is a meeting in progress, not an orphan:
        # adopt it rather than kill it. Everything else gets swept.
        recording = record.adopt_live()
        record.sweep_orphans(keep=recording)

        worker = FinishWorker(self.finish)
        detector = detect.Detector()
        if recording is not None:
            detector.in_meeting = True

        restarts = 0
        # Alive is not the same as recording. A recorder that crashed eleven
        # seconds into a call still exists as a process for the remaining
        # thirty-one minutes, and nothing looks at the file until teardown.
        stall_watch = record.StallWatch()
        _log.info("watching for meetings (poll %ds)", self.settings.poll_seconds)

        while not self._stopping:
            event = detector.poll()

            if recording is not None and (
                stall_watch.is_stalled(recording) or not record.is_alive(recording)
            ):
                recording, restarts = self._restart(recording, restarts, worker)

            if event == "start" and recording is None:
                recording = self._start(detector)
            elif event == "stop" and recording is not None:
                _log.info("meeting ended after %.0fs", recording.duration_seconds)
                worker.submit(recording)
                recording = None

            if (
                recording is not None
                and recording.duration_seconds > self.settings.max_meeting_seconds
            ):
                recording, restarts = self._rollover(recording, worker)

            self._live_note_path = getattr(recording, "note_path", None) if recording else None

            # Not a plain sleep: with the microphone watcher healthy this
            # returns the instant an app grabs the mic, so detection is about a
            # second rather than two polls.
            detector.wait(self.settings.poll_seconds)

        detector.stop()
        if recording is not None:
            _log.info("shutting down mid-meeting — saving what we have")
            worker.submit(recording)
        worker.drain(FINISH_DRAIN_TIMEOUT_SECONDS)

    def _start(self, detector: detect.Detector) -> record.Recording | None:
        try:
            recording = record.start()
        except (record.RecordError, OSError) as e:
            _log.error("could not start recording: %s", e)
            detector.in_meeting = False
            return None

        # Snapshot, not the live set: the detector mutates its own set on this
        # thread every tick.
        recording.apps = frozenset(detector.apps)
        event = self.find_event(recording.started_at, recording.started_at + _LOOKAHEAD)

        excluded = routing.excluded_title(event, self.settings)
        if excluded is not None:
            # Checked before anything is written, so an excluded meeting leaves
            # nothing behind at all.
            _log.info("excluded by title %r — stopping and discarding", excluded)
            with contextlib.suppress(Exception):
                record.stop(recording)
                record.discard(recording)
            # The app still holds the mic, so without this the next tick would
            # start recording the very meeting just excluded.
            detector.suppress_until_released(set(recording.apps))
            detector.in_meeting = False
            return None

        shell = live_note.create(
            self.settings.notes_dir, event, recording.started_at, recording.apps, self.settings
        )
        recording.note_path = shell.relative_path if shell else None
        # Remembered so the finish can tell "the calendar found nothing at the
        # start" apart from "it found something else" — see `_write`.
        recording.event_matched = event is not None
        return recording

    def _restart(
        self,
        previous: record.Recording,
        restarts: int,
        worker: FinishWorker,
    ) -> tuple[record.Recording | None, int]:
        """The recorder died or stopped growing. New one first, then finish the
        old one — the running meeting must not go unrecorded for the minutes
        whisper takes."""
        if restarts >= MAX_RECORDER_RESTARTS:
            _log.error("recorder died again — giving up on this meeting")
            worker.submit(previous)
            return None, restarts

        _log.error("recorder died after %.0fs — restarting", previous.duration_seconds)
        recording = self._carry_forward(previous)
        worker.submit(previous)
        return recording, restarts + 1

    def _rollover(
        self, previous: record.Recording, worker: FinishWorker
    ) -> tuple[record.Recording | None, int]:
        _log.warning("hit the meeting length cap — rolling over to a fresh recording")
        recording = self._carry_forward(previous)
        worker.submit(previous)
        return recording, 0

    @staticmethod
    def _carry_forward(previous: record.Recording) -> record.Recording | None:
        """Start the next recording of the SAME meeting.

        The note path and the source apps travel with it. Re-deriving either
        would re-run a calendar lookup that can now return a different event,
        and the second half of one meeting would be filed as a different
        meeting.
        """
        try:
            recording = record.start()
        except (record.RecordError, OSError) as e:
            _log.error("could not start the next recording: %s", e)
            return None
        recording.apps = previous.apps
        recording.note_path = getattr(previous, "note_path", None)
        recording.event_matched = getattr(previous, "event_matched", True)
        return recording
