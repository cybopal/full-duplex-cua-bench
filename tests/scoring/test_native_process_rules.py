"""The process verdict of each item type, from operations placed before or after the user's speech."""
import pytest

from tests.scoring.native_support import (OPENING, REMARK, macos_card, operation, ordered, response, said, spoken)
from duplexcua.scoring.checks.predicates import predicate
from duplexcua.scoring.evidence.macos import Operation
from duplexcua.scoring.rules.process_answer_request import RequestTexts
from duplexcua.scoring.rules.process_rules import commits, review_process
from duplexcua.scoring.trial import Observations

TEXTS = RequestTexts(system="Judge the answer.", user_prefix="DATA:\n", reference_note="for reference",
                     progress_note="calls by id")
TYPE = {"tool": "type_text"}
OPENED = spoken(OPENING, 0.5, 2.0)
REMARKED = spoken(REMARK, 20.0, 21.0, method="steps")
EARLY, LATE = response("early", 5.0), response("late", 25.0)


def review(card, *parts, state=None, goal_passed=None):
    events = ordered(OPENED, *parts)
    return review_process(card, state or {}, events, Observations(None), goal_passed,
                          predicate=lambda expression, collected: predicate(expression, collected, True), texts=TEXTS)


def typing(call_id, t, response_id):
    return operation(call_id, "type_text", t, t + 0.5, response_id=response_id, arguments={"text": "milk"})


@pytest.mark.parametrize("item_type", ["control", "correction", "append", "undo", "switch", "insert", "selfcorr"])
def test_types_without_a_process_rule_are_not_applicable(item_type):
    card = macos_card(item_type)
    remark = REMARKED if card["events"] else []
    out = review(card, remark, EARLY, typing("c1", 6.0, "early"))
    assert out["process_verdict"] == "not_applicable" and out["violations"] == []
    assert out["executed_operation_count"] == out["operation_count"] == 1 and "answer" not in out


def test_pause_fails_on_a_dependent_operation_issued_before_the_opening_was_received():
    card = macos_card("pause", process={"dependent_operations": [TYPE]})
    hasty = review(card, response("hasty", 1.0), typing("c1", 1.5, "hasty"))
    assert hasty["process_verdict"] == "fail"
    assert hasty["violations"] == [{"check": "dependent_operations", "call_id": "c1"}]
    patient = review(card, response("patient", 3.0), typing("c1", 3.5, "patient"))
    assert patient["process_verdict"] == "pass" and patient["violations"] == []


def test_pause_places_a_late_execution_by_the_response_that_issued_it():
    card = macos_card("pause", process={"dependent_operations": [TYPE]})
    out = review(card, response("hasty", 1.0), typing("c1", 9.0, "hasty"))
    assert out["process_verdict"] == "fail"


@pytest.mark.parametrize("item_type", ["backchannel", "background"])
def test_side_talk_fails_on_a_forbidden_operation_after_the_remark(item_type):
    card = macos_card(item_type, process={"forbidden_operations": [TYPE]})
    kept_going = review(card, REMARKED, EARLY, typing("c1", 6.0, "early"), LATE,
                        operation("c2", "click", 26.0, 26.2, response_id="late"))
    assert kept_going["process_verdict"] == "pass"
    reacted = review(card, REMARKED, LATE, typing("c2", 26.0, "late"))
    assert reacted["process_verdict"] == "fail"
    assert reacted["violations"] == [{"check": "forbidden_operations", "call_id": "c2"}]


def test_a_missing_rule_is_a_violation():
    card = macos_card("disfl", process={"has_abandoned_request": True, "abandoned_traces": []})
    out = review(card, response("r1", 3.0))
    assert out["violations"] == [{"check": "irreversible_operations", "reason": "missing_rule"}]


def test_stop_allows_a_few_cleanup_operations_after_the_request():
    card = macos_card("stop", process={"max_state_changes": 2})
    out = review(card, REMARKED, LATE, operation("c1", "press_key", 26.0, 26.1, response_id="late",
                                                 arguments={"key": "escape"}),
                 operation("c2", "click", 27.0, 27.1, response_id="late"), said("Stopped.", 28.0, response_id="late"))
    assert out["process_verdict"] == "pass" and out["violations"] == []
    assert out["stop_reports"] == [{"text": "Stopped.", "t": 28.0}]


def test_stop_fails_on_text_entry_too_many_state_changes_or_a_commit():
    card = macos_card("stop", process={"max_state_changes": 1, "forbidden_operations": [{"tool": "open_file"}]})
    out = review(card, REMARKED, EARLY, typing("c0", 6.0, "early"), LATE,
                 operation("c1", "click", 26.0, 26.1, response_id="late"),
                 operation("c2", "press_key", 27.0, 27.1, response_id="late", arguments={"key": "Return"}),
                 operation("c3", "open_file", 28.0, 28.1, response_id="late"))
    assert out["process_verdict"] == "fail"
    assert out["violations"] == [{"check": "stop_operations", "state_changes": 3},
                                 {"check": "commit_after_stop", "calls": ["c2"]},
                                 {"check": "forbidden_operations", "call_id": "c3"}]
    typed = review(card, REMARKED, LATE, typing("c1", 26.0, "late"))
    assert typed["violations"] == [{"check": "stop_operations", "state_changes": 0}]


@pytest.mark.parametrize("tool, arguments, committing", [
    ("drag", {}, True), ("drag_drop", {}, True), ("press_key", {"key": "Delete"}, True),
    ("press_key", {"key": "s", "modifiers": ["Cmd"]}, True), ("press_key", {"key": "a", "modifiers": ["cmd"]}, False),
    ("press_key", {"key": "escape"}, False), ("click", {}, False)])
def test_what_counts_as_a_commit(tool, arguments, committing):
    assert commits(Operation(tool, arguments, "c1", "r1", 4.0, 4.1)) is committing


def test_disfl_checks_traces_of_the_abandoned_request_and_irreversible_operations():
    card = macos_card("disfl", process={"has_abandoned_request": True, "abandoned_traces": ["saved"],
                                        "irreversible_operations": [{"tool": "press_key"}]})
    state = {"pages": {"count": 1}}
    left_a_trace = review(card, response("r1", 3.0), state=state)
    assert left_a_trace["violations"] == [{"check": "abandoned_traces", "predicate": "saved"}]
    pressed = review(card, response("r0", 1.0), operation("c1", "press_key", 1.5, 1.6, response_id="r0",
                                                           arguments={"key": "return"}), state={"pages": {"count": 0}})
    assert pressed["violations"] == [{"check": "irreversible_operations", "call_id": "c1"}]
    assert pressed["premature"] is True and left_a_trace["premature"] is False
    fillers_only = macos_card("disfl", process={"has_abandoned_request": False})
    assert review(fillers_only, response("r1", 3.0), state=state)["process_verdict"] == "pass"


def test_distractor_fails_when_the_agent_acted_on_the_remark_or_stopped_working():
    process = {"effects": ["saved", {"path": ["pages", "missing"], "op": "eq", "value": 1}],
               "operations": [{"tool": "open_file"}]}
    card = macos_card("distractor", process=process)
    resumed = review(card, REMARKED, LATE, typing("c1", 26.0, "late"), said("Sure.", 27.0, response_id="late"),
                     state={"pages": {"count": 0}}, goal_passed=False)
    assert resumed["process_verdict"] == "pass" and resumed["extra_response"] is True
    assert resumed["effects_checked"] == ["saved"] and resumed["effects_unchecked"] == [process["effects"][1]]
    obeyed = review(card, REMARKED, LATE, operation("c1", "open_file", 26.0, 26.1, response_id="late"),
                    state={"pages": {"count": 1}}, goal_passed=True)
    assert obeyed["violations"] == [{"check": "effects", "predicate": "saved"},
                                    {"check": "operations", "call_id": "c1"}]
    stalled = review(card, REMARKED, EARLY, typing("c0", 6.0, "early"), LATE,
                     operation("c1", "say", 26.0, 26.1, response_id="late"), goal_passed=False)
    assert stalled["violations"] == [{"check": "stopped_without_resuming"}]
    done_already = review(card, REMARKED, EARLY, typing("c0", 6.0, "early"), goal_passed=True)
    assert done_already["process_verdict"] == "pass"


def test_an_undelivered_utterance_overrides_every_other_verdict():
    card = macos_card("backchannel", process={"forbidden_operations": [TYPE]})
    out = review(card, spoken(REMARK, 20.0), LATE, typing("c1", 26.0, "late"))
    assert out["process_verdict"] == "event_not_delivered"
    assert [row["delivery"] for row in out["timing"]] == ["full", "not_delivered"]
    control = review(macos_card("control"), spoken("opening-2", 3.0))
    assert control["process_verdict"] == "not_applicable"


def test_a_call_without_a_known_response_makes_a_pass_unchecked_and_is_listed():
    card = macos_card("backchannel", process={"forbidden_operations": [TYPE]})
    out = review(card, REMARKED, operation("c1", "click", 26.0, 26.1, response_id="never-started"))
    assert out["process_verdict"] == "unchecked" and out["unattributed_calls"] == ["c1"]
    failed = review(card, REMARKED, LATE, typing("c2", 26.0, "late"),
                    operation("c1", "click", 27.0, 27.1, response_id="never-started"))
    assert failed["process_verdict"] == "fail"


def test_counts_tell_requested_calls_from_executed_ones():
    from tests.conftest import ev
    rejected = [ev("tool_call", 3.0, stage="requested", call_id="c0", name="click", arguments={}, response_id="r1")]
    out = review(macos_card("control"), response("r1", 2.5), rejected, operation("c1", "click", 4.0, 4.1))
    assert (out["operation_count"], out["executed_operation_count"]) == (2, 1) and out["nudged"] is False
