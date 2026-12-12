"""Every knob owlnotes has, in one dataclass, loaded from one TOML file.

Nothing here knows anything about the person running it. The defaults are
neutral: an empty calendar id means "no calendar", an empty summariser command
means "no summariser", and the notes directory is a plain folder under
`~/Documents`. A working install is a copy of `config.example.toml` with three
or four lines changed.

The capture, transcription and detection knobs live on
`unmumble.settings.SETTINGS`, not here, because unmumble owns those layers.
`Settings.apply_to_unmumble()` is the one place that pushes the handful of
values owlnotes lets you set from its own file into that object, so there is
exactly one direction of travel and no duplicated definitions.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "owlnotes" / "config.toml"

# Bundle id -> the name a human would call that app. Used for the note title
# when no calendar event matched ("Zoom call 14:03" beats "Meeting 14:03").
DEFAULT_APP_NAMES: dict[str, str] = {
    "us.zoom.xos": "Zoom",
    "com.microsoft.teams": "Teams",
    "com.microsoft.teams2": "Teams",
    "com.tinyspeck.slackmacgap": "Slack",
    "com.google.Chrome": "Chrome",
    "com.apple.Safari": "Safari",
    "com.brave.Browser": "Brave",
    "company.thebrowser.Browser": "Arc",
    "com.hnc.Discord": "Discord",
    "com.webex.meetingmanager": "Webex",
}


@dataclass
class Settings:
    # -- where notes land --------------------------------------------------
    # Every note, transcript and JSON sidecar is written under here. Nothing
    # is ever written outside it (`note.py` refuses a path that escapes).
    notes_dir: Path = Path.home() / "Documents" / "owlnotes"
    # Sub-folder of `notes_dir` used when nothing else decides. Folders are
    # created on demand.
    default_folder: str = "meetings"

    # -- calendar (entirely optional) --------------------------------------
    # Ids as your calendar provider reports them. Both empty = no routing by
    # calendar; a matched event still names the note.
    work_calendar_id: str = ""
    personal_calendar_id: str = ""
    # Folder each calendar's events are filed under. Empty = `default_folder`.
    work_folder: str = ""
    personal_folder: str = ""
    # An "event" longer than this is a day-block, a holiday or a festival, not
    # the call being recorded. Without the cap a four-day all-day event
    # overlaps every recording by its whole length and wins every match.
    max_event_hours: int = 5
    # The calendar lookup widens the recording's window by this much on each
    # side, because people join late and leave early.
    event_window_padding_minutes: int = 60

    # -- language ----------------------------------------------------------
    # Passed to whisper. "auto" lets whisper detect it per recording.
    default_language: str = "auto"
    # Calendar id -> language, for when one calendar is reliably one language.
    language_by_calendar: dict[str, str] = field(default_factory=dict)

    # -- routing when no calendar event matched ----------------------------
    # Bundle id -> folder under `notes_dir`. The fallback that stops a call
    # with no calendar entry landing in the wrong place: if you only ever use
    # one app for one kind of call, say so here.
    folder_by_app: dict[str, str] = field(default_factory=dict)
    app_names: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_APP_NAMES))

    # -- summariser (entirely optional) ------------------------------------
    # A command that reads the transcript on stdin and writes one JSON object
    # on stdout. Empty = no summariser; the note still gets written, it just
    # carries the transcript and nothing else. See README.
    summariser_command: list[str] = field(default_factory=list)
    # Several commands instead of one. Tried in order — the next only when the
    # one before gave nothing usable — or all at once with `summariser_race`.
    # When set, this replaces `summariser_command`.
    summariser_commands: list[list[str]] = field(default_factory=list)
    # Start every command at once and keep the first usable answer. Faster when
    # one engine is slow or stuck; costs a run of every engine on every meeting.
    summariser_race: bool = False
    summariser_timeout_seconds: int = 300

    # -- recording policy --------------------------------------------------
    # Shorter than this and it was a misfire, not a meeting.
    min_meeting_seconds: int = 120
    # Longer than this and the recording rolls over into a fresh one, so a
    # recorder's own hard cap can never end a meeting mid-sentence.
    max_meeting_seconds: int = 3 * 60 * 60
    poll_seconds: int = 5
    # Titles whose meetings you never want a note for, matched
    # case-insensitively as substrings of the matched event summary.
    exclude_titles: list[str] = field(default_factory=list)

    # -- passed through to unmumble ----------------------------------------
    whisper_cli: Path = Path("/opt/homebrew/bin/whisper-cli")
    whisper_model: Path = Path.home() / "models" / "ggml-large-v3.bin"
    vad_model: Path | None = None
    audiotap_app: Path = Path("/Applications/AudioTap.app")
    audioprocs: Path = Path("/usr/local/bin/audioprocs")
    corrections_path: Path | None = None
    glossary_path: Path | None = None
    meeting_bundle_ids: frozenset[str] = frozenset()
    keep_audio: bool = False
    quarantine_retention_days: int = 7

    @property
    def summariser_engines(self) -> list[list[str]]:
        """Every configured summariser command, in order. Empty = none."""
        if self.summariser_commands:
            return [list(c) for c in self.summariser_commands if c]
        return [list(self.summariser_command)] if self.summariser_command else []

    def folder_for_calendar(self, calendar_id: str | None) -> str:
        if calendar_id and calendar_id == self.work_calendar_id and self.work_folder:
            return self.work_folder
        if calendar_id and calendar_id == self.personal_calendar_id and self.personal_folder:
            return self.personal_folder
        return self.default_folder

    def language_for_calendar(self, calendar_id: str | None) -> str:
        if calendar_id and calendar_id in self.language_by_calendar:
            return self.language_by_calendar[calendar_id]
        return self.default_language

    def apply_to_unmumble(self) -> None:
        """Push the shared knobs onto `unmumble.settings.SETTINGS`.

        Called once at daemon start. Only fields owlnotes exposes in its own
        config move; everything else on that object keeps unmumble's default,
        so upgrading unmumble changes behaviour without owlnotes needing an
        edit.
        """
        from unmumble.settings import SETTINGS as U

        U.whisper_cli = self.whisper_cli
        U.whisper_model = self.whisper_model
        if self.vad_model is not None:
            U.vad_model = self.vad_model
        U.audiotap_app = self.audiotap_app
        U.audioprocs = self.audioprocs
        U.corrections_path = self.corrections_path
        U.glossary_path = self.glossary_path
        U.keep_audio = self.keep_audio
        U.quarantine_retention_days = self.quarantine_retention_days
        if self.meeting_bundle_ids:
            U.meeting_bundle_ids = frozenset(self.meeting_bundle_ids)


def _path(value: object) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return Path(value).expanduser()


def load(path: Path | str | None = None) -> Settings:
    """Read a TOML config into `Settings`. A missing file returns the defaults.

    Unknown keys are ignored rather than raising: a config written for a newer
    owlnotes must not stop an older one from recording. Keys that name a path
    are expanded, so `~/notes` works.
    """
    settings = Settings()
    config_path = Path(path).expanduser() if path else DEFAULT_CONFIG_PATH
    if not config_path.exists():
        return settings

    data = tomllib.loads(config_path.read_text(encoding="utf-8"))

    notes = data.get("notes", {})
    for key in ("default_folder", "work_folder", "personal_folder"):
        if isinstance(notes.get(key), str):
            setattr(settings, key, notes[key])
    if (p := _path(notes.get("dir"))) is not None:
        settings.notes_dir = p

    cal = data.get("calendar", {})
    for key in ("work_calendar_id", "personal_calendar_id"):
        if isinstance(cal.get(key), str):
            setattr(settings, key, cal[key])
    for key in ("max_event_hours", "event_window_padding_minutes"):
        if isinstance(cal.get(key), int):
            setattr(settings, key, cal[key])

    lang = data.get("language", {})
    if isinstance(lang.get("default"), str):
        settings.default_language = lang["default"]
    if isinstance(lang.get("by_calendar"), dict):
        settings.language_by_calendar = dict(lang["by_calendar"])

    routing = data.get("routing", {})
    if isinstance(routing.get("folder_by_app"), dict):
        settings.folder_by_app = dict(routing["folder_by_app"])
    if isinstance(routing.get("app_names"), dict):
        settings.app_names = {**DEFAULT_APP_NAMES, **routing["app_names"]}

    summ = data.get("summariser", {})
    if isinstance(summ.get("command"), list):
        settings.summariser_command = [str(x) for x in summ["command"]]
    if isinstance(summ.get("commands"), list):
        settings.summariser_commands = [
            [str(x) for x in c] for c in summ["commands"] if isinstance(c, list) and c
        ]
    if isinstance(summ.get("race"), bool):
        settings.summariser_race = summ["race"]
    if isinstance(summ.get("timeout_seconds"), int):
        settings.summariser_timeout_seconds = summ["timeout_seconds"]

    rec = data.get("recording", {})
    for key in ("min_meeting_seconds", "max_meeting_seconds", "poll_seconds"):
        if isinstance(rec.get(key), int):
            setattr(settings, key, rec[key])
    if isinstance(rec.get("exclude_titles"), list):
        settings.exclude_titles = [str(x) for x in rec["exclude_titles"]]
    if isinstance(rec.get("keep_audio"), bool):
        settings.keep_audio = rec["keep_audio"]
    if isinstance(rec.get("quarantine_retention_days"), int):
        settings.quarantine_retention_days = rec["quarantine_retention_days"]
    if isinstance(rec.get("bundle_ids"), list):
        settings.meeting_bundle_ids = frozenset(str(x) for x in rec["bundle_ids"])

    audio = data.get("audio", {})
    for key in (
        "whisper_cli",
        "whisper_model",
        "vad_model",
        "audiotap_app",
        "audioprocs",
        "corrections_path",
        "glossary_path",
    ):
        if (p := _path(audio.get(key))) is not None:
            setattr(settings, key, p)

    return settings


SETTINGS = Settings()
