"""Where the note goes and what it is called.

Both answers are derived, never stored, and every caller goes through the
functions here — the shell note written at detection and the finished note
written an hour later must resolve to the same path, or the finish overwrites a
different file than the one you were typing into.
"""

from __future__ import annotations

from datetime import datetime

from .calendar import CalendarEvent
from .settings import Settings

_UNSAFE = "/\\:#^[]|"


def safe_filename(text: str) -> str:
    """A note name that survives being a filename. Empty in, "Meeting" out."""
    cleaned = "".join(" " if ch in _UNSAFE else ch for ch in text)
    return " ".join(cleaned.split())[:120].strip() or "Meeting"


def app_label(apps: frozenset[str], settings: Settings) -> str:
    """Human name(s) for the bundle ids that held the microphone. "" if none."""
    names = sorted(settings.app_names.get(b, b) for b in apps if b)
    return " + ".join(dict.fromkeys(names))


def folder_for(
    event: CalendarEvent | None,
    apps: frozenset[str],
    settings: Settings,
) -> str:
    """Folder under `notes_dir`, in order: matched calendar, then source app,
    then the default.

    The source-app fallback is the interesting one. A call on an app you only
    ever use for one kind of conversation carries real information even with no
    calendar entry at all — a huddle with no invite is still that kind of call.
    A matched calendar event always beats it: a real event is fact, the app is
    an inference.
    """
    if event is not None:
        return settings.folder_for_calendar(event.calendar_id)
    for bundle_id in sorted(apps):
        if bundle_id in settings.folder_by_app:
            return settings.folder_by_app[bundle_id]
    return settings.default_folder


def title_for(
    event: CalendarEvent | None,
    started_at: datetime,
    apps: frozenset[str],
    settings: Settings,
    title_override: str | None = None,
) -> str:
    """The note's title.

    A matched event's summary wins. Failing that, a summariser's suggested
    title, if one was offered. Failing that, the source app plus the clock —
    "Slack call 16.08" tells you more than "Meeting 16.08" and costs nothing.
    Nothing at all known, and it is the bare timestamp.
    """
    if event is not None and event.summary:
        return safe_filename(event.summary)
    if title_override:
        return safe_filename(title_override)
    label = app_label(apps, settings)
    if not label:
        return safe_filename(f"Meeting {started_at:%H.%M}")
    return safe_filename(f"{label} call {started_at:%H.%M}")


def note_relative_path(
    event: CalendarEvent | None,
    started_at: datetime,
    apps: frozenset[str],
    settings: Settings,
    *,
    title_suffix: str = "",
    title_override: str | None = None,
) -> str:
    """`<folder>/<date> - <title>.md`, relative to `notes_dir`.

    The single place this string is composed. The shell note, the finished note
    and the daemon's rollover all call here rather than building it by hand.
    """
    folder = folder_for(event, apps, settings)
    title = title_for(event, started_at, apps, settings, title_override) + title_suffix
    return f"{folder}/{started_at:%Y-%m-%d} - {title}.md"


def transcript_relative_path(note_relative: str) -> str:
    """The verbatim transcript's path for a given summary note.

    A sibling `transcripts/` folder rather than one long file, so the summary
    note stays short enough to read and the transcript stays greppable.
    """
    folder, _, name = note_relative.rpartition("/")
    stem = name[:-3] if name.endswith(".md") else name
    return f"{folder}/transcripts/{stem} (transcript).md"


def json_relative_path(note_relative: str) -> str:
    folder, _, name = note_relative.rpartition("/")
    stem = name[:-3] if name.endswith(".md") else name
    return f"{folder}/transcripts/{stem}.json"


def excluded_title(event: CalendarEvent | None, settings: Settings) -> str | None:
    """The configured exclusion this meeting matched, or `None`.

    Checked at detection, before anything is written, so an excluded meeting
    leaves nothing behind to clean up.
    """
    if event is None or not event.summary:
        return None
    summary = event.summary.casefold()
    for pattern in settings.exclude_titles:
        if pattern.casefold() in summary:
            return pattern
    return None
