"""Fixtures. Every note test writes into a tmp_path, never a real notes folder."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from owlnotes.calendar import Attendee, CalendarEvent
from owlnotes.settings import Settings

START = datetime(2026, 1, 14, 10, 0)
END = START + timedelta(minutes=45)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        notes_dir=tmp_path / "notes",
        default_folder="meetings",
        work_calendar_id="cal-a",
        personal_calendar_id="cal-b",
        work_folder="work",
        personal_folder="personal",
    )


@pytest.fixture
def event() -> CalendarEvent:
    return CalendarEvent(
        summary="Roadmap review",
        start=START,
        end=END,
        calendar_id="cal-a",
        attendees=[
            Attendee(email="first@example.invalid", display_name="Alder Quinn"),
            Attendee(email="second@example.invalid", display_name="Bex Marlow"),
            Attendee(email="third@example.invalid", display_name="Cass Orrell", declined=True),
        ],
    )


@pytest.fixture(autouse=True)
def pristine_unmumble_settings():
    """`unmumble.settings.SETTINGS` is a mutable module-level object and
    `apply_to_unmumble` writes to it. Restore every field after each test so
    test order cannot matter."""
    import dataclasses

    from unmumble import settings as unmumble_settings

    saved = dict(dataclasses.asdict(unmumble_settings.SETTINGS))
    yield
    for key, value in saved.items():
        setattr(unmumble_settings.SETTINGS, key, value)
