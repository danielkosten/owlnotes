from __future__ import annotations

from owlnotes import settings as settings_mod

CONFIG = """
[notes]
dir = "~/elsewhere/notes"
default_folder = "calls"
work_folder = "work"

[calendar]
work_calendar_id = "cal-a"
max_event_hours = 3

[language]
default = "en"
by_calendar = { "cal-a" = "nl" }

[routing]
folder_by_app = { "us.zoom.xos" = "work" }
app_names = { "com.example.videocall" = "Example" }

[summariser]
command = ["mytool", "--json"]
timeout_seconds = 60

[recording]
min_meeting_seconds = 30
exclude_titles = ["daily standup"]
keep_audio = true
bundle_ids = ["us.zoom.xos"]

[audio]
whisper_model = "~/models/other.bin"
"""


def test_a_missing_file_gives_the_defaults(tmp_path):
    loaded = settings_mod.load(tmp_path / "nothing.toml")
    assert loaded == settings_mod.Settings()


def test_defaults_name_nobody_and_nothing():
    """Every default must be neutral: no employer, no person, no vault."""
    defaults = settings_mod.Settings()
    assert defaults.work_calendar_id == ""
    assert defaults.personal_calendar_id == ""
    assert defaults.summariser_command == []
    assert defaults.exclude_titles == []
    assert defaults.folder_by_app == {}
    assert defaults.default_language == "auto"


def test_every_section_loads(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    loaded = settings_mod.load(path)

    assert loaded.notes_dir.name == "notes"
    assert loaded.default_folder == "calls"
    assert loaded.work_calendar_id == "cal-a"
    assert loaded.max_event_hours == 3
    assert loaded.language_for_calendar("cal-a") == "nl"
    assert loaded.language_for_calendar("cal-b") == "en"
    assert loaded.folder_by_app == {"us.zoom.xos": "work"}
    assert loaded.summariser_command == ["mytool", "--json"]
    assert loaded.summariser_timeout_seconds == 60
    assert loaded.min_meeting_seconds == 30
    assert loaded.exclude_titles == ["daily standup"]
    assert loaded.keep_audio is True
    assert loaded.meeting_bundle_ids == frozenset({"us.zoom.xos"})
    assert loaded.whisper_model.name == "other.bin"


def test_paths_are_expanded(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[notes]\ndir = "~/somewhere"\n')
    assert "~" not in str(settings_mod.load(path).notes_dir)


def test_custom_app_names_extend_rather_than_replace(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[routing]\napp_names = { "com.example.videocall" = "Example" }\n')
    names = settings_mod.load(path).app_names
    assert names["com.example.videocall"] == "Example"
    assert names["us.zoom.xos"] == "Zoom"


def test_unknown_keys_are_ignored(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[notes]\ndir = "~/x"\nfuture_key = 1\n\n[not_a_section]\nx = 2\n')
    assert settings_mod.load(path).notes_dir.name == "x"


def test_folder_for_calendar_falls_back_to_the_default():
    s = settings_mod.Settings(default_folder="calls", work_calendar_id="cal-a", work_folder="")
    assert s.folder_for_calendar("cal-a") == "calls"
    assert s.folder_for_calendar(None) == "calls"


def test_the_example_config_parses():
    """The file people are told to copy has to actually load."""
    from pathlib import Path

    example = Path(__file__).resolve().parent.parent / "config.example.toml"
    loaded = settings_mod.load(example)
    assert loaded.default_folder == "meetings"
    assert loaded.summariser_command == []


def test_one_command_is_one_engine(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    loaded = settings_mod.load(path)
    assert loaded.summariser_engines == [["mytool", "--json"]]
    assert loaded.summariser_race is False


def test_several_commands_replace_the_single_one_and_can_race(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[summariser]\ncommand = ["old"]\ncommands = [["fast", "-q"], ["slow"]]\nrace = true\n'
    )
    loaded = settings_mod.load(path)
    assert loaded.summariser_engines == [["fast", "-q"], ["slow"]]
    assert loaded.summariser_race is True


def test_no_summariser_means_no_engines():
    assert settings_mod.Settings().summariser_engines == []
