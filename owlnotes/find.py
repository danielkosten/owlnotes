"""Find a meeting by who, when and what.

    owlnotes find pricing --with alder --days 14

"The meeting with Alder last week about pricing" is the question people
actually ask of a folder of notes, and grep answers it badly: it cannot filter
on who was there or when, and it ranks a passing mention in a transcript the
same as the meeting's own title.

So this filters first, on who and when, then ranks by where the words appear:
the title weighs most, then the people, then the note (your typed notes and the
summary), and the verbatim transcript only when nothing else matched — it is
the slow, noisy source, and a word said once in passing is weak evidence. Every
word must match somewhere in a meeting; when no meeting has them all, it falls
back to meetings with some of them and says so.

Each result quotes the best note line and the best transcript line with its
timestamp, so the answer is on screen without opening anything. Read-only: it
never writes a file.

Who was there comes from the frontmatter owlnotes already writes: `attendees`
(calendar fact) and `participants_guess` (a summariser's guess). It searches
the guess too, because finding a meeting is exactly where a guess is useful.
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import note
from .routing import json_relative_path

# Words that say nothing about which meeting you mean.
_STOP = frozenset(
    {"the", "a", "an", "and", "or", "about", "with", "met", "meeting", "call"}
    | {"my", "of", "on", "in", "to", "for"}
)

# Field weights. A word in the title is the strongest evidence a meeting is the
# one you mean; a word somewhere in an hour of transcript is the weakest.
_TITLE, _PEOPLE, _NOTE_CAP, _TRANSCRIPT = 3.0, 2.0, 3, 0.5


def fold(text: str) -> str:
    """Lowercase, accents off: "Zoë" and "zoe" are the same word."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


@dataclass
class Meeting:
    notes_dir: Path
    relative_path: str
    day: date
    title: str
    frontmatter: dict
    body: str
    _segments: list[dict] | None = field(default=None, repr=False)

    @property
    def people(self) -> list[str]:
        names = [str(p) for p in self.frontmatter.get("attendees") or []]
        names += [str(p) for p in self.frontmatter.get("participants_guess") or []]
        return names

    @property
    def segments(self) -> list[dict]:
        """The transcript as segments, read lazily from the JSON sidecar. Only
        consulted when the note itself did not match, or to quote a line."""
        if self._segments is None:
            try:
                path = note.resolve(self.notes_dir, json_relative_path(self.relative_path))
                rows = json.loads(path.read_text(encoding="utf-8")).get("segments", [])
            except (OSError, ValueError, AttributeError):
                rows = []
            self._segments = [r for r in rows if isinstance(r, dict)]
        return self._segments


@dataclass
class Result:
    meeting: Meeting
    score: float
    partial: bool = False
    note_line: str = ""
    said: tuple[str, str] | None = None


def meetings(notes_dir: Path) -> list[Meeting]:
    """Every finished or in-progress meeting note owlnotes wrote under
    `notes_dir`. Transcript notes and anything owlnotes did not write are
    skipped."""
    found: list[Meeting] = []
    if not notes_dir.exists():
        return found
    for path in sorted(notes_dir.rglob("*.md")):
        relative = path.relative_to(notes_dir).as_posix()
        loaded = note.read(notes_dir, relative)
        if loaded is None or not note.is_owned(loaded.frontmatter):
            continue
        if loaded.frontmatter.get("type") != "meeting":
            continue
        try:
            day = date.fromisoformat(str(loaded.frontmatter.get("date") or path.name[:10]))
        except ValueError:
            continue
        title = path.stem.split(" - ", 1)[-1]
        found.append(Meeting(notes_dir, relative, day, title, loaded.frontmatter, loaded.body))
    return found


def _score(meeting: Meeting, word: str) -> float:
    score = 0.0
    if word in fold(meeting.title):
        score += _TITLE
    if word in fold(" ".join(meeting.people)):
        score += _PEOPLE
    score += min(fold(meeting.body).count(word), _NOTE_CAP)
    if score == 0:
        said = sum(fold(str(s.get("text", ""))).count(word) for s in meeting.segments)
        score += _TRANSCRIPT * min(said, _NOTE_CAP)
    return score


def _best_note_line(body: str, words: list[str]) -> str:
    best, best_hits = "", 0
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ">")):
            continue
        hits = sum(w in fold(line) for w in words)
        if hits > best_hits:
            best, best_hits = line.lstrip("-* ").strip(), hits
    return best


def _best_said(segments: list[dict], words: list[str]) -> tuple[str, str] | None:
    best, best_hits = None, 0
    for seg in segments:
        text = str(seg.get("text", "")).strip()
        hits = sum(w in fold(text) for w in words)
        if hits > best_hits:
            best, best_hits = (str(seg.get("start", ""))[:8], text), hits
    return best


def search(
    notes_dir: Path,
    words: list[str],
    *,
    people: list[str] | None = None,
    days: int | None = None,
    since: date | None = None,
    until: date | None = None,
    today: date | None = None,
    limit: int = 5,
) -> list[Result]:
    """Meetings matching `words`, best first. Filters on `people` (every one
    must appear among who was there, or in the title) and on the date range
    before any word is scored."""
    today = today or date.today()
    if days is not None:
        since = max(since or date.min, today - timedelta(days=days))
    words = [w for w in (fold(w) for w in words) if len(w) > 1 and w not in _STOP]
    wanted = [fold(p) for p in people or []]

    pool: list[Meeting] = []
    for meeting in meetings(notes_dir):
        if (since and meeting.day < since) or (until and meeting.day > until):
            continue
        who = fold(" ".join(meeting.people) + " " + meeting.title)
        if all(p in who for p in wanted):
            pool.append(meeting)

    results: list[Result] = []
    for meeting in pool:
        per_word = [_score(meeting, w) for w in words]
        if all(per_word):
            results.append(Result(meeting, sum(per_word)))
    if words and not results:
        for meeting in pool:
            per_word = [_score(meeting, w) for w in words]
            if any(per_word):
                results.append(Result(meeting, sum(per_word), partial=True))

    results.sort(key=lambda r: (r.score, r.meeting.day), reverse=True)
    results = results[:limit]
    for result in results:
        if words:
            result.note_line = _best_note_line(result.meeting.body, words)
            result.said = _best_said(result.meeting.segments, words)
    return results


def render(results: list[Result]) -> str:
    if not results:
        return "No meeting found."
    out: list[str] = []
    if results[0].partial:
        out.append("(no meeting has every word; showing meetings with some of them)\n")
    for r in results:
        m = r.meeting
        who = ", ".join(m.people) or "people unknown"
        out.append(f"{m.day}  {m.title}  ·  {who}")
        if r.note_line:
            out.append(f"    note:  {r.note_line[:200]}")
        if r.said:
            out.append(f"    said:  [{r.said[0]}] {r.said[1][:200]}")
        out.append(f"    {m.notes_dir / m.relative_path}\n")
    return "\n".join(out)
