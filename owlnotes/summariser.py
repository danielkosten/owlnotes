"""An optional pass that turns a transcript into a few bullets.

owlnotes ships no model and calls no API. A summariser here is a command on
your machine: it gets the rendered transcript on stdin and writes one JSON
object on stdout. Any tool that can do that qualifies — a local model, a
coding agent's non-interactive mode, a five-line script against whatever
provider you already pay for.

    {
      "suggested_title": "...",
      "participants": ["...", "..."],
      "context": ["...", "..."],
      "decisions": ["...", "..."],
      "action_items": [{"title": "...", "owner": "...", "detail": "..."}]
    }

Every key is optional. A summariser that returns `{}`, times out, exits
non-zero or writes something that is not JSON costs you the bullets and
nothing else: the note is still written, still carries the whole transcript,
and is still the artefact you came for. That is deliberate — the summary is
the nice half, the transcript is the load-bearing half.

You can configure more than one command. By default they are tried in order,
and the next one runs only when the one before gave nothing usable. With
`race = true` they all start at once and the first usable answer wins — see
`RacingSummariser` for the measurement that made that worth having.

The one rule that is not configurable: **a guessed participant is rendered as a
guess.** See `participants_line`.
"""

from __future__ import annotations

import json
import logging
import queue
import subprocess
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ActionItem:
    title: str
    owner: str = ""
    detail: str = ""


@dataclass(frozen=True)
class Summary:
    context: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    action_items: list[ActionItem] = field(default_factory=list)
    # Both of these are SUGGESTIONS and are treated as such. A matched calendar
    # event overrides the title outright, and the participants never become the
    # note's `attendees`.
    suggested_title: str = ""
    participants: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.context or self.decisions or self.action_items)


@runtime_checkable
class Summariser(Protocol):
    """One method. Return a `Summary`; never raise."""

    def summarise(self, transcript: str) -> Summary: ...


def usable(summary: Summary) -> bool:
    """The quality check every answer faces before it is accepted.

    A summary that carries no context, no decision and no action item is not an
    answer, whatever produced it: a model that ran out of quota, answered in
    prose, or returned `{}` all look like this. A suggested title on its own
    does not count either — it is a suggestion, not a summary.
    """
    return not summary.empty


class NullSummariser:
    """The default. No command to configure, no model to download, no network."""

    def summarise(self, transcript: str) -> Summary:
        return Summary()


class SubprocessSummariser:
    """Runs a configured command, transcript on stdin, JSON on stdout.

    Degrades rather than raises, on every failure mode there is: the binary is
    missing, it hangs, it exits non-zero, it writes prose, it writes JSON of
    the wrong shape. Each one logs a warning and returns an empty `Summary`.
    """

    def __init__(self, command: list[str], *, timeout_seconds: int = 300) -> None:
        self._command = list(command)
        self._timeout = timeout_seconds

    def summarise(self, transcript: str) -> Summary:
        if not self._command:
            return Summary()
        try:
            result = subprocess.run(
                self._command,
                input=transcript,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            _log.warning("summariser: %s — writing the note without a summary", e)
            return Summary()
        if result.returncode != 0:
            _log.warning(
                "summariser: exited %d (%s) — writing the note without a summary",
                result.returncode,
                _last_line(result.stderr) or "no stderr",
            )
            return Summary()
        return parse(result.stdout)

    def __repr__(self) -> str:
        return f"SubprocessSummariser({self._command[0] if self._command else ''!r})"


def _last_line(stderr: str | None) -> str:
    """Why a command stopped. A CLI's stderr is mostly progress chatter; the
    reason (an exhausted quota, an expired login) is almost always the last
    line, and without it every failure reads the same in the log."""
    lines = [ln.strip() for ln in (stderr or "").splitlines() if ln.strip()]
    return lines[-1][:300] if lines else ""


class FallbackSummariser:
    """Several summarisers, tried in order; the first usable answer wins.

    An answer that fails `usable` moves on to the next engine exactly like a
    crash does. A command that exits 0 with an empty or useless answer is the
    common failure, not the rare one, and stopping there files a meeting with
    no summary while a working engine sat unused.
    """

    def __init__(self, engines: Sequence[Summariser]) -> None:
        self._engines = list(engines)

    def summarise(self, transcript: str) -> Summary:
        for engine in self._engines:
            try:
                summary = engine.summarise(transcript)
            except Exception:  # noqa: BLE001 — one engine must not end the chain
                _log.warning("summariser: %r raised — trying the next one", engine)
                continue
            if usable(summary):
                return summary
            _log.warning("summariser: %r gave nothing usable — trying the next one", engine)
        return Summary()


class RacingSummariser:
    """Several summarisers started at once; the first usable answer wins.

    Measured on a 29-minute meeting: run one after the other, the summary
    landed 4 minutes 22 seconds after the transcript. The first engine hung for
    its whole time limit, the second was out of quota, and only the third
    answered. Started together, the same engines produced the same summary in
    about 35 seconds, because a fast engine no longer waits behind a slow or
    stuck one.

    The cost is running every engine on every meeting. That is the trade, and
    it is why racing is off by default.

    An engine that raises, or answers with something that fails `usable`, is
    out of the race and the others carry on. The losers are not waited for:
    each runs on a daemon thread and a `SubprocessSummariser` is still bounded
    by its own `timeout_seconds`. `deadline_seconds` is the last guard, for an
    engine that ignores its own limit; when it passes, the note is written
    without a summary.
    """

    def __init__(self, engines: Sequence[Summariser], *, deadline_seconds: float) -> None:
        self._engines = list(engines)
        self._deadline = deadline_seconds

    def summarise(self, transcript: str) -> Summary:
        answers: queue.Queue[tuple[Summariser, Summary]] = queue.Queue()

        def run(engine: Summariser) -> None:
            try:
                summary = engine.summarise(transcript)
            except Exception:  # noqa: BLE001 — one engine must not end the race
                _log.warning("summariser: %r raised", engine)
                summary = Summary()
            answers.put((engine, summary))

        started = time.monotonic()
        for engine in self._engines:
            threading.Thread(
                target=run, args=(engine,), name="owlnotes-summarise", daemon=True
            ).start()
        for _ in self._engines:
            left = self._deadline - (time.monotonic() - started)
            try:
                engine, summary = answers.get(timeout=max(left, 0.01))
            except queue.Empty:
                _log.warning(
                    "summariser: no usable answer within %.0fs — writing the note without one",
                    self._deadline,
                )
                return Summary()
            took = time.monotonic() - started
            if usable(summary):
                _log.info("summariser: %r won the race (%.1fs)", engine, took)
                return summary
            _log.warning("summariser: %r gave nothing usable (%.1fs)", engine, took)
        return Summary()


def _strip_fences(text: str) -> str:
    """Models wrap JSON in ```json fences about half the time. Unwrap it."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v.strip() for v in value if isinstance(v, str) and v.strip()]


def _items(value: object) -> list[ActionItem]:
    """Rows missing a title are dropped, not guessed at. Extra keys ignored."""
    if not isinstance(value, list):
        return []
    items: list[ActionItem] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        items.append(
            ActionItem(
                title=title.strip(),
                owner=str(raw.get("owner", "")).strip(),
                detail=str(raw.get("detail", "")).strip(),
            )
        )
    return items


def _first_object(text: str) -> dict | None:
    """The first JSON object in `text`, wherever it sits.

    Models put prose on either side of the JSON: a preamble before it, and
    sometimes a sign-off after it that some agent setups append to every
    answer. Strict `json.loads` on the whole output fails on both.
    """
    decoder = json.JSONDecoder()
    at = text.find("{")
    while at != -1:
        try:
            data, _ = decoder.raw_decode(text, at)
        except json.JSONDecodeError:
            at = text.find("{", at + 1)
            continue
        if isinstance(data, dict):
            return data
        at = text.find("{", at + 1)
    return None


def parse(stdout: str) -> Summary:
    """Summariser output -> `Summary`. Anything unparseable is an empty one."""
    text = _strip_fences(stdout)
    if not text:
        return Summary()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = _first_object(text)
        if data is None:
            _log.warning("summariser: output was not JSON — writing the note without a summary")
            return Summary()
    if not isinstance(data, dict):
        return Summary()

    title = data.get("suggested_title")
    return Summary(
        context=_strings(data.get("context")),
        decisions=_strings(data.get("decisions")),
        action_items=_items(data.get("action_items")),
        suggested_title=title.strip() if isinstance(title, str) else "",
        participants=_strings(data.get("participants")),
    )


def participants_line(names: list[str]) -> str:
    """A guessed attendee list, rendered so nobody can mistake it for fact.

    This is the one piece of rendering owlnotes will not make configurable. A
    name a model inferred from a transcript is wrong often enough to matter,
    and a wrong name in a note is both silent and permanent — you read it back
    six months later and believe it. A missing name is obvious the moment you
    look. So the guess is kept (it is useful) and labelled (it is not fact),
    and it never gets promoted into the note's `attendees` field, which stays
    empty unless a calendar said otherwise.
    """
    if not names:
        return ""
    return "> Participants (guessed from the transcript, unverified): " + ", ".join(names)


def render_sections(summary: Summary) -> str:
    """`## Context`, `## Decisions`, `## Action items`, ready to drop into the
    note body. Empty string when there is nothing — never an empty heading."""
    parts: list[str] = []
    if summary.context:
        parts.append("## Context\n\n" + "\n".join(f"- {c}" for c in summary.context) + "\n")
    if summary.decisions:
        parts.append("## Decisions\n\n" + "\n".join(f"- {d}" for d in summary.decisions) + "\n")
    if summary.action_items:
        lines = [
            "## Action items",
            "",
            "> Suggested by the summariser, not checked by a human.",
            "",
        ]
        for item in summary.action_items:
            bits = [f"**{item.title}**"]
            if item.detail:
                bits.append(item.detail)
            if item.owner:
                bits.append(f"owner: {item.owner}")
            lines.append("- " + " — ".join(bits))
        parts.append("\n".join(lines) + "\n")
    if not parts:
        return ""
    return "\n".join(parts) + "\n"


# How long a race waits past the engines' own time limit before giving up on
# all of them. Only reached when an engine ignores its own limit.
RACE_GRACE_SECONDS = 30


def build(
    commands: Sequence[list[str]],
    *,
    timeout_seconds: int = 300,
    race: bool = False,
) -> Summariser:
    """The summariser your config asked for: none, one command, or several —
    tried in order, or raced when `race` is set. A single command (a plain list
    of strings) is accepted too."""
    if commands and all(isinstance(part, str) for part in commands):
        commands = [list(commands)]  # type: ignore[list-item]
    engines: list[Summariser] = [
        SubprocessSummariser(c, timeout_seconds=timeout_seconds) for c in commands if c
    ]
    if not engines:
        return NullSummariser()
    if len(engines) == 1:
        return engines[0]
    if race:
        return RacingSummariser(engines, deadline_seconds=timeout_seconds + RACE_GRACE_SECONDS)
    return FallbackSummariser(engines)
