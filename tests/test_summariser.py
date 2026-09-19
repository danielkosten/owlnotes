from __future__ import annotations

import json
import sys

from owlnotes import summariser
from owlnotes.summariser import (
    ActionItem,
    NullSummariser,
    SubprocessSummariser,
    Summariser,
    Summary,
)

PAYLOAD = {
    "suggested_title": "Budget handover",
    "participants": ["Alder Quinn", "Bex Marlow"],
    "context": ["The old vendor contract expires in March."],
    "decisions": ["Renew for one year, not three."],
    "action_items": [
        {"title": "Draft the renewal", "owner": "me", "detail": "before the end of the month"}
    ],
}


def test_null_summariser_satisfies_the_protocol():
    assert isinstance(NullSummariser(), Summariser)
    assert NullSummariser().summarise("anything").empty


def test_parse_reads_every_field():
    got = summariser.parse(json.dumps(PAYLOAD))
    assert got.suggested_title == "Budget handover"
    assert got.participants == ["Alder Quinn", "Bex Marlow"]
    assert got.context == ["The old vendor contract expires in March."]
    assert got.decisions == ["Renew for one year, not three."]
    assert got.action_items == [
        ActionItem(title="Draft the renewal", owner="me", detail="before the end of the month")
    ]


def test_parse_unwraps_a_fenced_code_block():
    fenced = "```json\n" + json.dumps(PAYLOAD) + "\n```"
    assert summariser.parse(fenced).suggested_title == "Budget handover"


def test_parse_finds_json_after_a_preamble():
    noisy = "Here is the summary you asked for.\n" + json.dumps(PAYLOAD)
    assert summariser.parse(noisy).suggested_title == "Budget handover"


def test_prose_parses_as_an_empty_summary():
    assert summariser.parse("I could not find anything useful.").empty


def test_empty_output_parses_as_an_empty_summary():
    assert summariser.parse("").empty


def test_an_action_item_without_a_title_is_dropped():
    got = summariser.parse(json.dumps({"action_items": [{"detail": "no title"}, {"title": "ok"}]}))
    assert [i.title for i in got.action_items] == ["ok"]


def test_non_string_list_entries_are_dropped():
    got = summariser.parse(json.dumps({"context": ["real", 7, "", None]}))
    assert got.context == ["real"]


def test_a_command_that_fails_costs_only_the_summary():
    failing = SubprocessSummariser([sys.executable, "-c", "raise SystemExit(3)"])
    assert failing.summarise("transcript").empty


def test_a_missing_binary_costs_only_the_summary():
    assert SubprocessSummariser(["/nonexistent/binary"]).summarise("x").empty


def test_a_command_that_times_out_costs_only_the_summary():
    slow = SubprocessSummariser(
        [sys.executable, "-c", "import time; time.sleep(5)"], timeout_seconds=1
    )
    assert slow.summarise("x").empty


def test_a_real_command_round_trips():
    script = f"import json,sys; sys.stdin.read(); print(json.dumps({PAYLOAD!r}))"
    got = SubprocessSummariser([sys.executable, "-c", script]).summarise("transcript")
    assert got.suggested_title == "Budget handover"


def test_build_returns_the_null_summariser_for_an_empty_command():
    assert isinstance(summariser.build([]), NullSummariser)


def test_participants_line_labels_the_guess():
    line = summariser.participants_line(["Alder Quinn"])
    assert line.startswith("> Participants (guessed from the transcript, unverified):")
    assert "Alder Quinn" in line


def test_no_participants_means_no_line():
    assert summariser.participants_line([]) == ""


def test_render_sections_emits_nothing_for_an_empty_summary():
    assert summariser.render_sections(Summary()) == ""


def test_render_sections_never_emits_an_empty_heading():
    rendered = summariser.render_sections(Summary(decisions=["Renew for one year."]))
    assert "## Decisions" in rendered
    assert "## Context" not in rendered
    assert "## Action items" not in rendered


def test_rendered_action_items_are_marked_as_unchecked():
    rendered = summariser.render_sections(Summary(action_items=[ActionItem(title="Draft it")]))
    assert "not checked by a human" in rendered
    assert "**Draft it**" in rendered
