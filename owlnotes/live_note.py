"""The note that exists while the meeting is still happening.

A transcript arrives minutes after the call ends. The thing you want to type
into arrives when the call starts. So owlnotes writes an empty shell at the
final path the moment it detects a meeting: a heading, and `## Notes`. You type
into it during the call; the finish pass reads that block back verbatim and
carries it into the finished note.

Three rules, each one a way this could quietly eat your typing:

- **The shell goes at the FINAL path**, computed by `routing`, not at a
  temporary one. A note you typed into for an hour and a finished note at a
  different path is the worst outcome available.
- **An existing shell is left alone**, never recreated. You may already be
  typing in it.
- **A note that is not a shell is never touched.** If something already sits at
  that path and it does not carry owlnotes' own ownership tag and shell state,
  this refuses and returns `None`. A missing shell costs you a place to type;
  a clobbered note costs you the note.

Honest about what it does not do: nothing here is atomic and nothing holds a
lock. `create` and `notes_section` each read then write with no lock, and your
editor holds no lock either. Anything typed between the finish pass reading
`## Notes` and writing the finished note lands after that read and is lost.
That window is a few seconds wide and is accepted rather than fixed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import note as note_mod
from .calendar import CalendarEvent, attendees_of
from .routing import note_relative_path, title_for
from .settings import Settings

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Shell:
    relative_path: str
    started_at: datetime


def is_shell(notes_dir: Path, relative_path: str) -> bool:
    existing = note_mod.read(notes_dir, relative_path)
    if existing is None:
        return False
    return (
        note_mod.is_owned(existing.frontmatter)
        and existing.frontmatter.get("note_state") == note_mod.STATE_SHELL
    )


def create(
    notes_dir: Path,
    event: CalendarEvent | None,
    started_at: datetime,
    apps: frozenset[str],
    settings: Settings,
) -> Shell | None:
    """Write the shell, or return `None`. Never raises: a shell must never
    cost a recording."""
    try:
        relative_path = note_relative_path(event, started_at, apps, settings)
        title = title_for(event, started_at, apps, settings)

        existing = note_mod.read(notes_dir, relative_path)
        if existing is not None:
            if is_shell(notes_dir, relative_path):
                return Shell(relative_path=relative_path, started_at=started_at)
            _log.warning(
                "live note: %s already exists and is not a shell — leaving it", relative_path
            )
            return None

        frontmatter = {
            "type": "meeting",
            "source": note_mod.SOURCE_TAG,
            "note_state": note_mod.STATE_SHELL,
            "date": f"{started_at:%Y-%m-%d}",
            "start": f"{started_at:%H:%M}",
            "attendees": attendees_of(event),
        }
        note_mod.write(
            notes_dir,
            relative_path,
            frontmatter,
            f"# {title}\n\n{note_mod.NOTES_HEADING}\n\n",
        )
        return Shell(relative_path=relative_path, started_at=started_at)
    except Exception:  # noqa: BLE001 — a shell must never cost a recording
        _log.warning("live note: could not create a shell", exc_info=True)
        return None


def remove_if_untouched(notes_dir: Path, relative_path: str) -> bool:
    """Delete the shell at `relative_path` if nobody typed in it. True if deleted.

    For a recording that was thrown away: too short, no speech, or garbage. A
    mic grab is not always a meeting — a voice message sent from a browser looks
    exactly like a call to the detector — and each one used to leave an empty
    "Chrome call 18.50" shell behind for good.

    Untouched means a shell (`is_shell`) whose body holds nothing but headings.
    One typed character anywhere keeps it. A note owlnotes did not write, or
    one already finished, is never touched. Never raises: a leftover shell is
    clutter, a lost note is not.
    """
    try:
        if not is_shell(notes_dir, relative_path):
            return False
        existing = note_mod.read(notes_dir, relative_path)
        if existing is None:
            return False
        for line in existing.body.splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                return False
        note_mod.resolve(notes_dir, relative_path).unlink()
        return True
    except Exception:  # noqa: BLE001 — a cleanup must never cost anything
        _log.warning("live note: could not remove empty shell %s", relative_path, exc_info=True)
        return False


def notes_section(notes_dir: Path, relative_path: str) -> str:
    """Your typed `## Notes` block, verbatim, heading included.

    Sliced from the heading to the next `## ` or the end of the file and
    returned raw. Never re-wrapped, re-ordered or tidied: your words are input,
    not output. `""` when the note is absent, not owlnotes', or the block is
    empty.
    """
    existing = note_mod.read(notes_dir, relative_path)
    if existing is None or not note_mod.is_owned(existing.frontmatter):
        return ""

    body = existing.body
    start = body.find(note_mod.NOTES_HEADING)
    if start == -1:
        return ""
    after = start + len(note_mod.NOTES_HEADING)
    next_heading = body[after:].find("\n## ")
    section = body[start : after + next_heading] if next_heading != -1 else body[start:]
    if not section[len(note_mod.NOTES_HEADING) :].strip():
        return ""
    return section
