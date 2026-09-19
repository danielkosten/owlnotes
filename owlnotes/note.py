"""Reading and writing the markdown notes, and nothing else.

Three files per meeting, all under `settings.notes_dir`:

    <folder>/2026-01-14 - Weekly sync.md                      the note you read
    <folder>/transcripts/2026-01-14 - Weekly sync (transcript).md   every word
    <folder>/transcripts/2026-01-14 - Weekly sync.json         the segments

The summary note is short on purpose. The transcript is long and lives beside
it, linked both ways, so the note stays skimmable and the words stay grepable.
The JSON carries the per-segment speaker and source labels for anything you
want to build on top.

There is no YAML dependency. The frontmatter this writes is a flat block of
`key: value` lines with list values rendered inline, which is what every
markdown reader already understands, and the parser here reads exactly that
back. Nothing else in owlnotes parses frontmatter, so the two halves cannot
drift.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from unmumble.types import Segment

from .calendar import CalendarEvent, attendees_of

_log = logging.getLogger(__name__)

FRONTMATTER_FENCE = "---"
SOURCE_TAG = "owlnotes"
NOTES_HEADING = "## Notes"
STATE_SHELL = "shell"
STATE_FINAL = "final"


@dataclass(frozen=True)
class NoteFile:
    relative_path: str
    frontmatter: dict
    body: str


def resolve(notes_dir: Path, relative_path: str) -> Path:
    """An absolute path inside `notes_dir`, or a `ValueError`.

    Titles come from calendar summaries and from summariser output, and both
    are text owlnotes did not write. `routing.safe_filename` strips the
    separators, and this refuses anything that escaped anyway — two independent
    guards, because a path traversal here writes over files the user cares
    about far more than any meeting note.
    """
    path = (notes_dir / relative_path).resolve()
    if not path.is_relative_to(notes_dir.resolve()):
        raise ValueError(f"{relative_path!r} escapes the notes directory")
    return path


def _render_value(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(json.dumps(str(v), ensure_ascii=False) for v in value) + "]"
    if isinstance(value, int | float):
        return str(value)
    text = str(value)
    if not text or text != text.strip() or text[0] in "[{\"'>|#&*!%@`" or ":" in text:
        return json.dumps(text, ensure_ascii=False)
    return text


def render_frontmatter(data: dict) -> str:
    lines = [FRONTMATTER_FENCE]
    lines += [f"{key}: {_render_value(value)}" for key, value in data.items()]
    lines.append(FRONTMATTER_FENCE)
    return "\n".join(lines) + "\n"


def _parse_value(raw: str) -> object:
    text = raw.strip()
    if text in ("null", ""):
        return None
    if text == "true":
        return True
    if text == "false":
        return False
    if text.startswith("[") or text.startswith('"'):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
    try:
        return int(text)
    except ValueError:
        return text


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """`(frontmatter, body)`. A note with no frontmatter gives `({}, text)`."""
    if not text.startswith(FRONTMATTER_FENCE):
        return {}, text
    lines = text.splitlines()
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == FRONTMATTER_FENCE)
    except StopIteration:
        return {}, text
    data: dict = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(":")
        if sep and key.strip():
            data[key.strip()] = _parse_value(value)
    return data, "\n".join(lines[end + 1 :]).lstrip("\n")


def read(notes_dir: Path, relative_path: str) -> NoteFile | None:
    try:
        text = resolve(notes_dir, relative_path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    frontmatter, body = parse_frontmatter(text)
    return NoteFile(relative_path=relative_path, frontmatter=frontmatter, body=body)


def is_owned(frontmatter: dict) -> bool:
    """True only for a note owlnotes itself wrote.

    The permission slip for overwriting anything. A note that does not carry
    this tag is somebody's hand-written file that happens to sit at the path we
    computed, and it is left alone.
    """
    return frontmatter.get("source") == SOURCE_TAG


def write(notes_dir: Path, relative_path: str, frontmatter: dict, body: str) -> Path:
    path = resolve(notes_dir, relative_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_frontmatter(frontmatter) + "\n" + body, encoding="utf-8")
    return path


def segment_payload(segments: list[Segment]) -> list[dict]:
    return [
        {"start": s.start, "end": s.end, "speaker": s.speaker, "text": s.text, "source": s.source}
        for s in segments
    ]


def segments_from_payload(rows: list[dict]) -> list[Segment]:
    """Inverse of `segment_payload`. A row missing a key is skipped, not
    filled in with a guess — a made-up timestamp is worse than a gap."""
    segments: list[Segment] = []
    for row in rows:
        try:
            segments.append(
                Segment(
                    start=row["start"],
                    end=row["end"],
                    speaker=row["speaker"],
                    text=row["text"],
                    source=row["source"],
                )
            )
        except (KeyError, TypeError):
            _log.warning("skipping a malformed transcript segment")
    return segments


def write_json(notes_dir: Path, relative_path: str, segments: list[Segment]) -> Path:
    path = resolve(notes_dir, relative_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"segments": segment_payload(segments)}
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def write_transcript_note(
    notes_dir: Path,
    relative_path: str,
    *,
    title: str,
    date_str: str,
    body: str,
    speaker_labels: bool,
    summary_link: str,
) -> Path:
    provenance = "> Verbatim, from local Whisper. Nothing here was rewritten.\n"
    if not speaker_labels:
        provenance += "> Only one audio track was captured, so speakers are not labelled.\n"
    provenance += f"> Summary: [[{summary_link}]]\n\n"
    frontmatter = {
        "type": "meeting-transcript",
        "source": SOURCE_TAG,
        "date": date_str,
        "meeting": f"[[{summary_link}]]",
    }
    return write(
        notes_dir,
        relative_path,
        frontmatter,
        f"# {title} — full transcript\n\n{provenance}{body}\n",
    )


def write_meeting_note(
    notes_dir: Path,
    relative_path: str,
    *,
    title: str,
    started_at: datetime,
    ended_at: datetime,
    event: CalendarEvent | None,
    language: str,
    speaker_labels: bool,
    segments: list[Segment],
    transcript_body: str,
    summary_sections: str = "",
    notes_section: str = "",
    participants_guess: list[str] | None = None,
    participants_line: str = "",
    source_app: str = "",
    banner: str = "",
) -> str:
    """Write all three files. Returns the summary note's relative path.

    `attendees` in the frontmatter is calendar fact and nothing else: it is
    empty when no event matched, even when a summariser offered a confident
    list of names. That list goes in `participants_guess` and is rendered as a
    labelled guess in the body. The two are never merged — see
    `summariser.participants_line` for why that line is drawn hard.
    """
    from .routing import json_relative_path, transcript_relative_path

    date_str = f"{started_at:%Y-%m-%d}"
    json_path = write_json(notes_dir, json_relative_path(relative_path), segments)

    transcript_relative = transcript_relative_path(relative_path)
    summary_link = Path(relative_path).stem
    write_transcript_note(
        notes_dir,
        transcript_relative,
        title=title,
        date_str=date_str,
        body=transcript_body,
        speaker_labels=speaker_labels,
        summary_link=summary_link,
    )

    frontmatter = {
        "type": "meeting",
        "source": SOURCE_TAG,
        "note_state": STATE_FINAL,
        "date": date_str,
        "start": f"{started_at:%H:%M}",
        "duration_min": round((ended_at - started_at).total_seconds() / 60),
        "language": language,
        "speaker_labels": speaker_labels,
        "attendees": attendees_of(event),
        "participants_guess": list(participants_guess) if participants_guess else None,
        "source_app": source_app or None,
        "transcript_path": str(json_path),
        "recording_started_at": started_at.isoformat(),
        "recording_ended_at": ended_at.isoformat(),
    }

    header = f"# {title}\n\n"
    if participants_line:
        header += f"{participants_line}\n\n"
    if not speaker_labels:
        header += "> Only one audio track was captured, so speakers are not labelled.\n\n"
    if banner:
        header += f"{banner}\n\n"
    notes_block = f"{notes_section.rstrip()}\n\n" if notes_section.strip() else ""
    attendees = attendees_of(event)
    attendee_block = ""
    if attendees:
        attendee_block = "## Attendees\n\n" + "\n".join(f"- {a}" for a in attendees) + "\n\n"
    transcript_stem = Path(transcript_relative).stem
    body = (
        f"{header}{notes_block}{attendee_block}{summary_sections}"
        f"## Transcript\n\nFull verbatim transcript: [[{transcript_stem}]]\n"
    )

    path = write(notes_dir, relative_path, frontmatter, body)
    _log.info("wrote %s", path.name)
    return relative_path
