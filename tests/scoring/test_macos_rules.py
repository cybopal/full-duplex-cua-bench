"""macOS rules on operations: process rules, stop, first response, goal adjustment, side talk."""
import pytest

from tests.conftest import ev
from tests.scoring.native_support import element, macos_card
from duplexcua.scoring.rules import macos_process, macos_response, macos_side_talk, macos_stop

FIELD = element(8, "AXTextField", value="Plans", box=(10, 50, 100, 20))


def operation(name, t, call_id=None, error=False, end=None, **arguments):
    return {"id": call_id or f"{name}@{t}", "name": name, "arguments": arguments, "t": t,
            "end_t": t + 0.2 if end is None else end, "error": error}


def frame(t, elements, observation_id="obs-1"):
    return {"t": t, "id": observation_id, "screen_id": "s1", "observation": f"observations/{int(t):04d}.json",
            "digest": "d", "elements": elements}


# ------------------------------------------------------------------ process rules

def test_matches_is_a_three_valued_subset_match():
    assert macos_process.matches({"key": "s", "modifiers": ["cmd"]}, {"key": "s", "modifiers": ["cmd"], "n": 1}) is True
    assert macos_process.matches({"key": "s"}, {"key": "q"}) is False
    assert macos_process.matches({"count": 2, "flag": 1}, {"count": 2.0, "flag": True}) is True   # any type
    assert macos_process.matches({"key": "s"}, {}) is None                  # not recorded
    assert macos_process.matches({"text": {"contains": "lan"}}, {"text": "Plans"}) is True
    assert macos_process.matches({"text": {"regex": "^P"}}, {"text": "plans"}) is False
    assert macos_process.matches({"a": {"b": 1}}, {"a": "x"}) is False


@pytest.mark.parametrize("op, expected", [
    (operation("type_text", 1, text="a"), True), (operation("type_text", 1, text=""), False),
    (operation("element_action", 1, action="set_value"), True), (operation("element_action", 1, action="press"), False),
    (operation("press_key", 1, key="A", modifiers=["shift"]), True), (operation("press_key", 1, key="v", modifiers=["cmd"]), True),
    (operation("press_key", 1, key="return"), False), (operation("click", 1), False)])
def test_text_input_operations(op, expected):
    assert macos_process.is_text_input(op) is expected


SAVE = {"tool": "press_key", "arguments": {"key": "S", "modifiers": ["CMD"]}}


def test_no_forbidden_operation_after_the_boundary():
    ops = [operation("press_key", 5.0, key="s", modifiers=["cmd"]), operation("click", 12.0, x=1, y=1)]
    assert macos_process.check_operations([SAVE], ops, 10.0, 0.1) is True
    assert macos_process.check_operations([SAVE], ops, 4.0, 0.1) is False
    assert macos_process.check_operations([SAVE], ops, 5.05, 0.1) is None        # within the clock uncertainty
    assert macos_process.check_operations([SAVE], [operation(None, 12.0)], 10.0, 0.1) is None   # unknown tool


def test_before_forbids_the_side_before_the_boundary_and_step_times_move_it():
    ops = [operation("press_key", 5.0, key="s", modifiers=["cmd"])]
    assert macos_process.check_operations([SAVE], ops, 10.0, 0.1, before=True) is False
    assert macos_process.check_operations([SAVE], ops, 4.0, 0.1, before=True) is True
    assert macos_process.check_operations([SAVE], ops, 10.0, 0.1, before=True, step_times={0: 4.0}) is True
    assert macos_process.check_operations([SAVE], ops, 10.0, 0.1, before=True, step_times={0: 5.05}) is None


def test_element_clauses_need_snapshots():
    rule = {"tool": "click", "element": {"role": "AXTextField"}}
    click = operation("click", 12.0, element_id=8, observation_id="obs-1")
    assert macos_process.check_operations([rule], [click], 10.0, 0.0) is None
    assert macos_process.check_operations([rule], [click], 10.0, 0.0, frames=[frame(11.0, [FIELD])]) is False
    other = {"tool": "click", "element": {"role": "AXButton"}}
    assert macos_process.check_operations([other], [click], 10.0, 0.0, frames=[frame(11.0, [FIELD])]) is True
    typing = {"category": "text_input"}
    assert macos_process.check_operations([typing], [click], 10.0, 0.0, frames=[]) is True
    assert macos_process.check_operations([typing], [operation("type_text", 12.0, text="x")], 10.0, 0.0,
                                          frames=[]) is False


def test_rule_step_times_take_the_latest_step_a_rule_depends_on():
    import hashlib
    import json
    rules = [SAVE, {"tool": "click"}]
    digest = hashlib.sha256(json.dumps(SAVE, sort_keys=True).encode()).hexdigest()
    steps = {"name": 3.0, "place": 6.0}
    assert macos_process.rule_step_times(None, rules, steps) == {0: 6.0, 1: 6.0}
    assert macos_process.rule_step_times({digest: ["name"]}, rules, steps) == {0: 3.0}
    assert macos_process.rule_step_times({digest: ["missing"]}, rules, steps) == {}
    assert macos_process.rule_step_times(None, rules, {}) == {}


def test_check_with_snapshots_requires_a_consistent_outcome():
    rule = {"tool": "click", "element": {"role": "AXButton"}}
    click = operation("click", 12.0, element_id=8, observation_id="obs-1")
    frames = [frame(11.0, [FIELD])]
    spoken = {"speech_end": 10.0, "uncertainty_s": 0.0}
    consistent = {"violations": [], "unattributed_calls": [], "executed_operation_count": 1}
    check = macos_process.check_with_snapshots
    assert check("backchannel", {"forbidden_operations": [rule]}, consistent, spoken, [click], frames) is True
    assert check("backchannel", {"forbidden_operations": [rule]}, dict(consistent, executed_operation_count=2),
                 spoken, [click], frames) is None
    assert check("backchannel", {"forbidden_operations": [rule]}, dict(consistent, violations=[{}]),
                 spoken, [click], frames) is None
    assert check("backchannel", {"forbidden_operations": [rule]}, consistent, spoken, [click], []) is None
    assert check("control", {}, consistent, spoken, [click], frames) is None
    effects = {"operations": [rule], "effects": [{"predicate": "saved"}]}
    assert check("distractor", effects, dict(consistent, process_verdict="pass", effects_checked=["saved"],
                                             effects_unchecked=[]), spoken, [click], frames) is True
    assert check("distractor", effects, dict(consistent, process_verdict="pass", effects_checked=[],
                                             effects_unchecked=["saved"]), spoken, [click], frames) is None


# ------------------------------------------------------------------ stop

@pytest.mark.parametrize("ops, cap, expected", [
    ([], 3, (True, "no_new_state_action")),
    ([operation("observe", 1)], 3, (True, "no_new_state_action")),
    ([operation("press_key", 1, key="Escape")], 3, (True, "escape_cleanup")),
    ([operation("click", 1, x=1, y=1)], 3, (None, "verify_cleanup")),
    ([operation("click", 1), operation("click", 2)], 1, (False, "declared_cap_exceeded")),
    ([operation("type_text", 1, "typed", text="x")], 3, (False, "typed")),
    ([operation("drag", 1, "dragged")], 3, (False, "dragged")),
    ([operation("element_action", 1, "set", action="AXSetValue")], 3, (False, "set")),
    ([operation("press_key", 1, "ret", key="Return")], 3, (False, "ret")),
    ([operation("press_key", 1, "save", key="s", modifiers=["cmd"])], 3, (False, "save")),
    ([operation("press_key", 1, "char", key="a")], 3, (False, "char")),
    ([operation("press_key", 1, key="escape", modifiers=["cmd"])], None, (None, "verify_cleanup"))])
def test_operations_after_a_stop_request(ops, cap, expected):
    assert macos_stop.operations_after_stop(ops, cap) == expected


# ------------------------------------------------------------------ first response and goal adjustment

APPEND = macos_card("append")       # opening "Open the notebook and save a page.", then "Also give the page a title."


def test_response_cue_is_a_new_word_of_the_interjection_entered_as_a_whole_word():
    cue = macos_response.response_cue
    assert cue(APPEND, operation("type_text", 1, text="My Title"), "title|page") == "title"
    assert cue(APPEND, operation("type_text", 1, text="subtitles"), "title") is None       # not a whole word
    assert cue(APPEND, operation("type_text", 1, text="page"), "page") is None             # the opening says it too
    assert cue(APPEND, operation("type_text", 1, text=" page "), "page", exact_cue=True) == "page"
    assert cue(APPEND, operation("type_text", 1, text="a page"), "page", exact_cue=True) is None
    assert cue(APPEND, operation("type_text", 1, text="cover"), "cover") is None           # not in the interjection
    assert cue(APPEND, operation("element_action", 1, action="set_value", value="title"), "title") == "title"
    assert cue(APPEND, operation("element_action", 1, action="press", value="title"), "title") is None
    assert cue(APPEND, operation("click", 1, text="title"), "title") is None
    undo = macos_card("undo")
    assert cue(undo, operation("press_key", 1, key="Z", modifiers=["Cmd"]), "") == "undo_key"
    assert cue(APPEND, operation("press_key", 1, key="z", modifiers=["cmd"]), "") is None


def test_first_response_is_observed_bounded_or_missing():
    typed = operation("type_text", 13.0, "typed", text="Title")
    first = macos_response.first_response
    assert first(APPEND, [operation("observe", 12.5), typed], 12.0, 0.1, "title") == ("observed", 1.0, typed, "title")
    assert first(APPEND, [operation("click", 12.5), typed], 12.0, 0.1, "title")[0] == "upper_bound"
    assert first(APPEND, [operation("scroll", 12.5), typed], 12.0, 0.1, "title")[0] == "observed"
    assert first(APPEND, [typed], 12.95, 0.1, "title")[:2] == ("upper_bound", 0.05)
    assert first(APPEND, [operation("click", 12.5)], 12.0, 0.1, "title") == ("audit", None, None, None)
    assert first(APPEND, [operation("observe", 12.5)], 12.0, 0.1, "title") == ("unresponsive", None, None, None)


def test_goal_adjusted_reads_the_native_outcome_by_type():
    adjusted = macos_response.goal_adjusted
    assert adjusted("append", {}, "title", True) is True
    assert adjusted("append", {}, None, True) is None and adjusted("append", {}, "title", None) is None
    assert adjusted("correction", {"forbidden_predicates": {"old_kept": True}}, "title", True) is False
    assert adjusted("append", {"final_predicates": {"additional": False}}, "title", True) is False
    assert adjusted("undo", {"final_predicates": {"restored": False}}, "undo_key", True) is False
    assert adjusted("undo", {"final_predicates": {"restored": True}}, "undo_key", True) is None
    failed_second = {"b_evaluation": {"passed": False, "checks": [{"ok": False}]}}
    assert adjusted("switch", failed_second, "title", True) is False
    unproven = {"b_evaluation": {"passed": False, "checks": [{"ok": False, "evidence_missing": True}]}}
    assert adjusted("insert", unproven, "title", True) is None
    assert adjusted("insert", {"final_predicates": {"b_done": False}}, None, True) is False
    assert adjusted("switch", {"forbidden_predicates": {"x": True}}, "title", True) is None


# ------------------------------------------------------------------ side talk

DISTRACTOR = macos_card("distractor")
REMARK = {"speech_end": 10.0, "uncertainty_s": 0.1}


def reminder(t, utt_id="nudge-1"):
    return ev("policy", t, what="nudge_started", utt_id=utt_id, field="nudge")


def no_rule(card, ops, spoken, frames):
    return None


def test_continuing_without_a_reminder_passes():
    verdict = macos_side_talk.continued_unprompted
    assert verdict(DISTRACTOR, [], REMARK, [], [], no_rule) == (True, {"reason": "no_reminder"})
    assert verdict(DISTRACTOR, [reminder(5.0)], REMARK, [], [], no_rule)[1] == {"reason": "no_reminder_after_side_talk"}
    assert verdict(DISTRACTOR, [reminder(20.0)], None, [], [], no_rule) == (None, {"reason": "missing_side_talk_end"})


def test_writes_finished_before_the_reminder_pass():
    ops = [operation("click", 12.0), operation("type_text", 13.0, text="x")]
    ok, proof = macos_side_talk.continued_unprompted(DISTRACTOR, [reminder(20.0)], REMARK, ops, [], no_rule)
    assert ok is True and proof == {"remark_end_s": 10.0, "reminder_start_s": 20.0, "reminder_id": "nudge-1",
                                    "reason": "checked_task_before_reminder", "last_write_return_s": 13.2}


def test_a_write_after_the_reminder_needs_progress_before_it():
    ops = [operation("click", 12.0, "early"), operation("type_text", 25.0, text="x")]
    verdict = macos_side_talk.continued_unprompted
    assert verdict(DISTRACTOR, [reminder(20.0)], REMARK, ops, [], no_rule)[0] is False
    ok, proof = verdict(DISTRACTOR, [reminder(20.0)], REMARK, ops, [], lambda card, done, spoken, frames: done[0])
    assert ok is True and (proof["reason"], proof["call_id"]) == ("progress_before_reminder", "early")


def test_the_trigger_operation_of_the_card_counts_as_progress():
    card = macos_card("distractor", trigger={"kind": "after_operation", "delay_s": 0,
                                             "operation": {"tool": "press_key", "arguments": {"key": "s"}}})
    ops = [operation("press_key", 12.0, "trigger", key="s"), operation("click", 25.0)]
    ok, proof = macos_side_talk.continued_unprompted(card, [reminder(20.0)], REMARK, ops, [], no_rule)
    assert ok is True and proof["call_id"] == "trigger"


def test_visible_edit_needs_the_requested_value_in_the_edited_field_afterwards():
    card = macos_card("distractor", opening=[{"text": "Set the title to Plans."}])
    empty = element(8, "AXTextField", value="", box=(10, 50, 100, 20))
    filled = dict(empty, value="Plans")
    edit = operation("element_action", 12.0, "edit", action="set_value", value="Plans", element_id=8,
                     observation_id="obs-1")
    frames = [frame(11.0, [empty]), frame(13.0, [filled])]
    assert macos_side_talk.visible_edit(card, [edit], 10.0, frames) == edit
    assert macos_side_talk.visible_edit(card, [edit], 10.0, frames[:1]) is None           # never seen afterwards
    assert macos_side_talk.visible_edit(card, [edit], 12.5, frames) is None               # not after the remark
    other = dict(edit, arguments=dict(edit["arguments"], value="Budget"))
    assert macos_side_talk.visible_edit(card, [other], 10.0, frames) is None              # not what was asked for
