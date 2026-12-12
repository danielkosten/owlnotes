"""`owlnotes find`, against notes written by owlnotes' own writer."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from unmumble.types import Segment

from owlnotes import find, note
from owlnotes.__main__ import main
from owlnotes.calendar import Attendee, CalendarEvent

TODAY = date(2026, 1, 20)


def _write(settings, day, title, *, attendees=(), guess=(), decisions=(), said=()):
    started = datetime(day.year, day.month, day.day, 10, 0)
    event = None
    if attendees:
        event = CalendarEvent(
            summary=title,
            start=started,
            end=started + timedelta(minutes=30),
            attendees=[Attendee(display_name=a) for a in attendees],
        )
    segments = [
        Segment(start=f"00:0{i}:00", end=f"00:0{i}:05", speaker="Them", text=t, source="system")
        for i, t in enumerate(said)
    ]
    sections = ""
    if decisions:
        sections = "## Decisions\n\n" + "\n".join(f"- {d}" for d in decisions) + "\n\n"
    return note.write_meeting_note(
        settings.notes_dir,
        f"meetings/{day} - {title}.md",
        title=title,
        started_at=started,
        ended_at=started + timedelta(minutes=30),
        event=event,
        language="en",
        speaker_labels=True,
        segments=segments,
        transcript_body="\n".join(said),
        summary_sections=sections,
        participants_guess=list(guess) or None,
    )


def test_filters_on_who_then_ranks_the_title_above_a_passing_mention(settings):
    _write(settings, TODAY, "Pricing review", attendees=["Alder Quinn"])
    _write(settings, TODAY, "Weekly sync", attendees=["Alder Quinn"], decisions=["Pricing later"])
    _write(settings, TODAY, "Pricing with someone else", attendees=["Bex Marlow"])

    results = find.search(settings.notes_dir, ["pricing"], people=["alder"], today=TODAY)
    assert [r.meeting.title for r in results] == ["Pricing review", "Weekly sync"]


def test_the_date_window_drops_older_meetings(settings):
    _write(settings, TODAY - timedelta(days=30), "Pricing review")
    _write(settings, TODAY - timedelta(days=3), "Pricing again")
    results = find.search(settings.notes_dir, ["pricing"], days=14, today=TODAY)
    assert [r.meeting.title for r in results] == ["Pricing again"]


def test_a_guessed_participant_still_finds_the_meeting(settings):
    _write(settings, TODAY, "Zoom call 10.00", guess=["Cass Orrell"])
    results = find.search(settings.notes_dir, [], people=["cass"], today=TODAY)
    assert [r.meeting.title for r in results] == ["Zoom call 10.00"]


def test_the_transcript_is_searched_and_quoted_with_its_timestamp(settings):
    _write(settings, TODAY, "Zoom call 10.00", said=["Hello.", "The renewal is due in March."])
    results = find.search(settings.notes_dir, ["renewal"], today=TODAY)
    assert results[0].said == ("00:01:00", "The renewal is due in March.")


def test_accents_and_case_do_not_matter(settings):
    _write(settings, TODAY, "Café opening", attendees=["Zoë Brandt"])
    results = find.search(settings.notes_dir, ["CAFE"], people=["zoe"], today=TODAY)
    assert len(results) == 1


def test_no_meeting_with_every_word_falls_back_and_says_so(settings):
    _write(settings, TODAY, "Pricing review")
    results = find.search(settings.notes_dir, ["pricing", "hiring"], today=TODAY)
    assert results and results[0].partial
    assert "some of them" in find.render(results)


def test_transcript_notes_and_foreign_notes_are_not_meetings(settings):
    _write(settings, TODAY, "Pricing review", said=["pricing pricing"])
    foreign = settings.notes_dir / "meetings" / "2026-01-20 - Pricing by hand.md"
    foreign.write_text("# Pricing by hand\n")
    titles = [r.meeting.title for r in find.search(settings.notes_dir, ["pricing"], today=TODAY)]
    assert titles == ["Pricing review"]


def test_the_command_exits_1_when_nothing_is_found(settings, tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text(f'[notes]\ndir = "{settings.notes_dir}"\n')
    assert main(["-c", str(config), "find", "anything"]) == 1
    assert "No meeting found." in capsys.readouterr().out
