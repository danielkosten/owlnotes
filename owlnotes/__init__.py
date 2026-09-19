"""owlnotes — a meeting notetaker for macOS that owes nothing to any meeting app.

It watches which processes hold the microphone, records the call when one does,
hands the audio to unmumble, and writes a markdown note.

    from owlnotes import settings
    from owlnotes.daemon import Daemon

    Daemon(settings.load()).run()

The layers below this one are separate packages:

- https://github.com/danielkosten/audiotap  — capture, in Swift
- https://github.com/danielkosten/unmumble  — audio in, clean text out

owlnotes contains no audio code. It decides *when* to record and *what to do
with the words*.
"""

from __future__ import annotations

from .calendar import (
    Attendee,
    CalendarEvent,
    CalendarProvider,
    NullCalendarProvider,
    StaticCalendarProvider,
)
from .settings import Settings, load
from .summariser import (
    ActionItem,
    NullSummariser,
    SubprocessSummariser,
    Summariser,
    Summary,
)

__version__ = "0.1.0"

__all__ = [
    "ActionItem",
    "Attendee",
    "CalendarEvent",
    "CalendarProvider",
    "NullCalendarProvider",
    "NullSummariser",
    "Settings",
    "StaticCalendarProvider",
    "SubprocessSummariser",
    "Summariser",
    "Summary",
    "__version__",
    "load",
]
