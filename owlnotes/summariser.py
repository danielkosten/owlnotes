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

The one rule that is not configurable: **a guessed participant is rendered as a
guess.** See `participants_line`.
"""

from __future__ import annotations

import json
import logging
import subprocess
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
                "summariser: exited %d — writing the note without a summary", result.returncode
            )
            return Summary()
        return parse(result.stdout)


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


def parse(stdout: str) -> Summary:
    """Summariser output -> `Summary`. Anything unparseable is an empty one."""
    text = _strip_fences(stdout)
    if not text:
        return Summary()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # The last line is often the JSON, after a model's preamble.
        tail = text.splitlines()[-1] if text.splitlines() else ""
        try:
            data = json.loads(tail)
        except json.JSONDecodeError:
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


def build(command: list[str], *, timeout_seconds: int = 300) -> Summariser:
    """The summariser your config asked for — a real one, or the null one."""
    if not command:
        return NullSummariser()
    return SubprocessSummariser(command, timeout_seconds=timeout_seconds)
