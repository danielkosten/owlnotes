"""`owlnotes run`, two commands for finding out why it is not working, and one
for finding a meeting again.

owlnotes run                 watch for meetings, forever
owlnotes doctor              check every external piece before you trust it
owlnotes transcribe a.wav    one file, one note, no daemon
owlnotes find pricing --with alder --days 14
                             a meeting by who, when and what
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime
from pathlib import Path

from . import note, routing
from . import settings as settings_mod
from .daemon import Daemon


def _configure_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def doctor(settings: settings_mod.Settings) -> int:
    """Check every piece owlnotes cannot install for you, and say which is
    missing. Run this before wondering why a meeting produced nothing."""
    from unmumble.settings import SETTINGS as U

    settings.apply_to_unmumble()
    checks: list[tuple[str, bool, str]] = [
        ("notes directory", settings.notes_dir.parent.exists(), str(settings.notes_dir)),
        ("recorder app", U.audiotap_app.exists(), str(U.audiotap_app)),
        ("microphone reader", U.audioprocs.exists(), str(U.audioprocs)),
        ("whisper-cli", U.whisper_cli.exists(), str(U.whisper_cli)),
        ("whisper model", U.whisper_model.exists(), str(U.whisper_model)),
        ("VAD model (optional)", U.vad_model.exists(), str(U.vad_model)),
        (
            "summariser (optional)",
            bool(settings.summariser_engines),
            " | ".join(" ".join(c) for c in settings.summariser_engines) or "not configured",
        ),
    ]
    failed = 0
    for name, ok, detail in checks:
        mark = "ok  " if ok else "MISS"
        if not ok and "optional" not in name:
            failed += 1
        print(f"{mark}  {name}: {detail}")
    if failed:
        print(f"\n{failed} required piece(s) missing — see the README's Requirements section.")
    return 1 if failed else 0


def transcribe_file(settings: settings_mod.Settings, wav_path: Path) -> int:
    """One WAV in, one note out. The whole pipeline minus detection and
    recording, which is what you want when testing a config."""
    from unmumble import corrections
    from unmumble import transcribe as transcribe_mod
    from unmumble.types import MIC_SOURCE

    settings.apply_to_unmumble()
    started_at = datetime.fromtimestamp(wav_path.stat().st_mtime)
    raw = transcribe_mod.transcribe(
        wav_path, lang=settings.default_language, diarize=False, mono_source=MIC_SOURCE
    )
    segments, _ = corrections.apply(raw)
    body = transcribe_mod.render(segments)

    from .summariser import build, participants_line, render_sections

    summary = build(
        settings.summariser_engines,
        timeout_seconds=settings.summariser_timeout_seconds,
        race=settings.summariser_race,
    ).summarise(body)
    relative_path = routing.note_relative_path(
        None, started_at, frozenset(), settings, title_override=summary.suggested_title
    )
    title = routing.title_for(None, started_at, frozenset(), settings, summary.suggested_title)
    written = note.write_meeting_note(
        settings.notes_dir,
        relative_path,
        title=title,
        started_at=started_at,
        ended_at=datetime.now(),
        event=None,
        language=settings.default_language,
        speaker_labels=False,
        segments=segments,
        transcript_body=body,
        summary_sections=render_sections(summary),
        participants_guess=summary.participants,
        participants_line=participants_line(summary.participants),
    )
    print(settings.notes_dir / written)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="owlnotes", description=__doc__)
    parser.add_argument("-c", "--config", type=Path, help="path to config.toml")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="watch for meetings and write notes, forever")
    sub.add_parser("doctor", help="check the external pieces")
    one = sub.add_parser("transcribe", help="transcribe one WAV into a note")
    one.add_argument("wav", type=Path)
    find = sub.add_parser("find", help="find a meeting by who, when and what")
    find.add_argument("words", nargs="*", help="what it was about, e.g. pricing renewal")
    find.add_argument(
        "--with", dest="people", action="append", default=[], help="someone in it (repeatable)"
    )
    find.add_argument("--days", type=int, help="only the last N days")
    find.add_argument("--since", type=date.fromisoformat, help="YYYY-MM-DD")
    find.add_argument("--until", type=date.fromisoformat, help="YYYY-MM-DD")
    find.add_argument("--limit", type=int, default=5)

    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    settings = settings_mod.load(args.config)

    if args.command == "doctor":
        return doctor(settings)
    if args.command == "transcribe":
        return transcribe_file(settings, args.wav)
    if args.command == "find":
        from . import find as find_mod

        results = find_mod.search(
            settings.notes_dir,
            args.words,
            people=args.people,
            days=args.days,
            since=args.since,
            until=args.until,
            limit=args.limit,
        )
        print(find_mod.render(results))
        return 0 if results else 1
    Daemon(settings).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
