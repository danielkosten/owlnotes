from __future__ import annotations

from datetime import datetime

from owlnotes import live_note, note

START = datetime(2026, 1, 14, 16, 8)
ZOOM = frozenset({"us.zoom.xos"})


def test_a_shell_lands_at_the_final_path(settings, event):
    shell = live_note.create(settings.notes_dir, event, START, ZOOM, settings)
    assert shell.relative_path == "work/2026-01-14 - Roadmap review.md"
    assert (settings.notes_dir / shell.relative_path).exists()


def test_a_shell_carries_an_empty_notes_heading(settings):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    body = (settings.notes_dir / shell.relative_path).read_text()
    assert note.NOTES_HEADING in body


def test_creating_twice_leaves_the_first_shell_alone(settings):
    first = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    path = settings.notes_dir / first.relative_path
    path.write_text(path.read_text() + "- typed during the call\n")
    second = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    assert second.relative_path == first.relative_path
    assert "- typed during the call" in path.read_text()


def test_a_note_someone_else_wrote_is_never_overwritten(settings):
    from owlnotes.routing import note_relative_path

    # A hand-written note sitting at exactly the path the shell wants.
    relative = note_relative_path(None, START, ZOOM, settings)
    path = settings.notes_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# My own note\n\nnothing to do with owlnotes\n")

    assert live_note.create(settings.notes_dir, None, START, ZOOM, settings) is None
    assert path.read_text() == "# My own note\n\nnothing to do with owlnotes\n"


def test_notes_section_returns_what_was_typed_verbatim(settings):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    path = settings.notes_dir / shell.relative_path
    path.write_text(path.read_text() + "-  they want it   by March\n")
    section = live_note.notes_section(settings.notes_dir, shell.relative_path)
    assert section.startswith(note.NOTES_HEADING)
    assert "-  they want it   by March" in section


def test_notes_section_stops_at_the_next_heading(settings):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    path = settings.notes_dir / shell.relative_path
    path.write_text(path.read_text() + "- mine\n\n## Transcript\n\n- not mine\n")
    section = live_note.notes_section(settings.notes_dir, shell.relative_path)
    assert "- mine" in section
    assert "- not mine" not in section


def test_an_empty_notes_block_reads_as_nothing(settings):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    assert live_note.notes_section(settings.notes_dir, shell.relative_path) == ""


def test_notes_section_of_a_foreign_note_is_empty(settings):
    relative = "meetings/foreign.md"
    note.write(settings.notes_dir, relative, {"source": "something else"}, "## Notes\n\n- theirs\n")
    assert live_note.notes_section(settings.notes_dir, relative) == ""


def test_is_shell_is_false_for_a_missing_note(settings):
    assert not live_note.is_shell(settings.notes_dir, "meetings/nothing.md")


def test_an_untouched_shell_is_removed(settings):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    assert live_note.remove_if_untouched(settings.notes_dir, shell.relative_path)
    assert not (settings.notes_dir / shell.relative_path).exists()


def test_a_shell_with_one_typed_line_is_kept(settings):
    shell = live_note.create(settings.notes_dir, None, START, ZOOM, settings)
    path = settings.notes_dir / shell.relative_path
    path.write_text(path.read_text() + "x\n")
    assert not live_note.remove_if_untouched(settings.notes_dir, shell.relative_path)
    assert path.exists()


def test_removal_never_touches_a_note_owlnotes_did_not_write(settings):
    path = settings.notes_dir / "meetings" / "mine.md"
    path.parent.mkdir(parents=True)
    path.write_text("# Mine\n\n## Notes\n")
    assert not live_note.remove_if_untouched(settings.notes_dir, "meetings/mine.md")
    assert path.exists()


def test_removal_of_a_missing_note_is_a_quiet_no(settings):
    assert not live_note.remove_if_untouched(settings.notes_dir, "meetings/gone.md")
