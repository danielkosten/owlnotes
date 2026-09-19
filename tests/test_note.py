from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from unmumble.types import Segment

from owlnotes import note

START = datetime(2026, 1, 14, 10, 0)
END = START + timedelta(minutes=45)

SEGMENTS = [
    Segment(
        start="00:00:01", end="00:00:04", speaker="Me", text="Shall we start?", source="microphone"
    ),
    Segment(
        start="00:00:05", end="00:00:09", speaker="Them", text="Yes, go ahead.", source="system"
    ),
]


def _write(settings, **kwargs):
    defaults = dict(
        title="Roadmap review",
        started_at=START,
        ended_at=END,
        event=None,
        language="en",
        speaker_labels=True,
        segments=SEGMENTS,
        transcript_body="Me: Shall we start?\nThem: Yes, go ahead.",
    )
    defaults.update(kwargs)
    return note.write_meeting_note(
        settings.notes_dir, "meetings/2026-01-14 - Roadmap review.md", **defaults
    )


def test_frontmatter_round_trips():
    data = {"type": "meeting", "attendees": ["Alder Quinn"], "duration_min": 45, "prep": None}
    parsed, body = note.parse_frontmatter(note.render_frontmatter(data) + "\n# Title\n")
    assert parsed == data
    assert body.startswith("# Title")


def test_a_note_without_frontmatter_parses_as_body():
    parsed, body = note.parse_frontmatter("# Just a note\n")
    assert parsed == {}
    assert body == "# Just a note\n"


def test_values_with_colons_survive_the_round_trip():
    data = {"title": "Plan: phase two"}
    parsed, _ = note.parse_frontmatter(note.render_frontmatter(data))
    assert parsed == data


def test_resolve_refuses_to_escape_the_notes_directory(settings):
    with pytest.raises(ValueError):
        note.resolve(settings.notes_dir, "../../elsewhere.md")


def test_writing_produces_all_three_files(settings):
    relative = _write(settings)
    root = settings.notes_dir
    assert (root / relative).exists()
    assert (root / "meetings/transcripts/2026-01-14 - Roadmap review (transcript).md").exists()
    assert (root / "meetings/transcripts/2026-01-14 - Roadmap review.json").exists()


def test_the_note_links_to_its_transcript(settings):
    relative = _write(settings)
    text = (settings.notes_dir / relative).read_text()
    assert "[[2026-01-14 - Roadmap review (transcript)]]" in text


def test_attendees_come_only_from_the_calendar(settings, event):
    relative = _write(settings, event=event)
    frontmatter, _ = note.parse_frontmatter((settings.notes_dir / relative).read_text())
    assert frontmatter["attendees"] == ["Alder Quinn", "Bex Marlow"]


def test_a_guessed_participant_never_becomes_an_attendee(settings):
    """The guardrail. A model's guess is kept, labelled, and kept out of the
    field that other tools read as fact."""
    relative = _write(
        settings,
        participants_guess=["Alder Quinn"],
        participants_line="> Participants (guessed from the transcript, unverified): Alder Quinn",
    )
    text = (settings.notes_dir / relative).read_text()
    frontmatter, body = note.parse_frontmatter(text)
    assert frontmatter["attendees"] == []
    assert frontmatter["participants_guess"] == ["Alder Quinn"]
    assert "guessed from the transcript, unverified" in body


def test_a_mono_recording_says_so_in_the_note(settings):
    relative = _write(settings, speaker_labels=False)
    body = (settings.notes_dir / relative).read_text()
    assert "speakers are not labelled" in body


def test_typed_notes_are_carried_in_verbatim(settings):
    typed = "## Notes\n\n- they want it by March\n-   ragged   spacing kept\n"
    relative = _write(settings, notes_section=typed)
    body = (settings.notes_dir / relative).read_text()
    assert "-   ragged   spacing kept" in body


def test_the_json_sidecar_round_trips_the_segments(settings):
    import json

    _write(settings)
    path = settings.notes_dir / "meetings/transcripts/2026-01-14 - Roadmap review.json"
    rows = json.loads(path.read_text())["segments"]
    assert note.segments_from_payload(rows) == SEGMENTS


def test_a_malformed_segment_row_is_skipped_not_guessed():
    rows = [{"start": "00:00:01"}, *note.segment_payload(SEGMENTS)]
    assert note.segments_from_payload(rows) == SEGMENTS


def test_ownership_tag_gates_overwriting():
    assert note.is_owned({"source": note.SOURCE_TAG})
    assert not note.is_owned({"source": "someone else"})
    assert not note.is_owned({})
