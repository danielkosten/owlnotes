from __future__ import annotations

import json
import sys
import time

from owlnotes import summariser
from owlnotes.summariser import (
    ActionItem,
    FallbackSummariser,
    NullSummariser,
    RacingSummariser,
    SubprocessSummariser,
    Summariser,
    Summary,
    usable,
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


def test_parse_finds_json_with_prose_after_it():
    noisy = "Here you go:\n" + json.dumps(PAYLOAD, indent=2) + "\n\nDone. Anything else?"
    assert summariser.parse(noisy).suggested_title == "Budget handover"


def test_parse_skips_braces_in_prose_before_the_json():
    noisy = "Using {placeholders} as asked.\n" + json.dumps(PAYLOAD)
    assert summariser.parse(noisy).decisions == ["Renew for one year, not three."]


def test_a_failing_command_logs_why_it_stopped(caplog):
    script = "import sys; sys.stderr.write('progress\\nERROR: quota used up\\n'); sys.exit(2)"
    SubprocessSummariser([sys.executable, "-c", script]).summarise("x")
    assert "quota used up" in caplog.text


# -- several engines: fakes, never a real model --------------------------

GOOD = Summary(context=["The contract expires in March."])
OTHER = Summary(decisions=["Renew for a year."])


class Fake:
    """An engine that answers `summary` after `delay` seconds, or raises."""

    def __init__(self, name, summary=None, *, delay=0.0, raises=False):
        self.name, self.summary, self.delay, self.raises = name, summary, delay, raises
        self.calls = 0

    def summarise(self, transcript):
        self.calls += 1
        time.sleep(self.delay)
        if self.raises:
            raise RuntimeError(f"{self.name} is down")
        return self.summary or Summary()

    def __repr__(self):
        return self.name


def test_usable_needs_content_not_just_a_title():
    assert not usable(Summary())
    assert not usable(Summary(suggested_title="A title", participants=["Alder Quinn"]))
    assert usable(GOOD)


def test_fallback_moves_on_from_an_unusable_answer():
    empty, good = Fake("empty"), Fake("good", GOOD)
    assert FallbackSummariser([empty, good]).summarise("t") == GOOD
    assert empty.calls == good.calls == 1


def test_fallback_moves_on_from_a_crash_and_stops_at_the_first_good_answer():
    broken, good, never = Fake("broken", raises=True), Fake("good", GOOD), Fake("never", OTHER)
    assert FallbackSummariser([broken, good, never]).summarise("t") == GOOD
    assert never.calls == 0


def test_fallback_with_nothing_usable_is_an_empty_summary():
    assert FallbackSummariser([Fake("a"), Fake("b", raises=True)]).summarise("t").empty


def test_the_race_keeps_the_first_usable_answer_not_the_first_engine():
    slow, fast = Fake("slow", OTHER, delay=2.0), Fake("fast", GOOD, delay=0.05)
    started = time.monotonic()
    got = RacingSummariser([slow, fast], deadline_seconds=10).summarise("t")
    assert got == GOOD
    assert time.monotonic() - started < 1.5  # did not wait for the slow one


def test_a_fast_useless_answer_does_not_win_the_race():
    useless, good = Fake("useless", delay=0.0), Fake("good", GOOD, delay=0.2)
    assert RacingSummariser([useless, good], deadline_seconds=5).summarise("t") == GOOD


def test_a_crashing_engine_is_out_of_the_race_and_the_rest_carry_on():
    broken, good = Fake("broken", raises=True), Fake("good", GOOD, delay=0.1)
    assert RacingSummariser([broken, good], deadline_seconds=5).summarise("t") == GOOD


def test_the_race_gives_up_at_its_deadline():
    stuck = Fake("stuck", GOOD, delay=3.0)
    started = time.monotonic()
    assert RacingSummariser([stuck], deadline_seconds=0.2).summarise("t").empty
    assert time.monotonic() - started < 1.0


def test_build_picks_the_shape_the_config_asked_for():
    one = ["tool", "--json"]
    assert isinstance(summariser.build([one]), SubprocessSummariser)
    assert isinstance(summariser.build(one), SubprocessSummariser)  # a single command still works
    assert isinstance(summariser.build([one, ["other"]]), FallbackSummariser)
    assert isinstance(summariser.build([one, ["other"]], race=True), RacingSummariser)
