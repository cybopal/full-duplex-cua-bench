"""The item-rule language (text, operation, snapshot and state tests) and the hooks that interpret it."""
import pytest

from tests.scoring.native_support import element, macos_card
from duplexcua.scoring.rules.macos_item_rules import ItemRules
from duplexcua.scoring.rules.macos_rule_language import Scope, condition, operation_test, snapshot_test, text_test
from duplexcua.scoring.rules.macos_state_expr import evaluate


def operation(name, t, call_id=None, error=False, label="", **arguments):
    return {"id": call_id or f"{name}@{t}", "name": name, "arguments": arguments, "t": t, "end_t": t + 0.2,
            "error": error, "label": label}


def frame(t, elements, observation_id="obs-1", **fields):
    return {"t": t, "id": observation_id, "screen_id": "s1", "observation": f"observations/{int(t):04d}.json",
            "digest": f"digest-{t}", "elements": elements, **fields}


def scope(sets=None, frames=(), boundary=10.0, **more):
    return Scope(sets=sets or {}, frames=list(frames), boundary=boundary, **more)


# ------------------------------------------------------------------ text tests

@pytest.mark.parametrize("test, text, expected", [
    ("lan", "Plans", True), ("LAN", "Plans", False),
    ({"contains": "lan", "casefold": True}, "PLANS", True), ({"equals": "plans", "lower": True}, "Plans", True),
    ({"equals": "plans", "strip": ". "}, " plans.", True), ({"equals": "plans", "strip": None}, "\tplans\n", True),
    ({"startswith": "Pl"}, "Plans", True), ({"endswith": "ns"}, "Plans", True),
    ({"regex": r"a\w"}, "Plans", True), ({"match": r"a\w"}, "Plans", False), ({"match": "Pl"}, "Plans", True),
    ({"any_of": ["x", "Pl"]}, "Plans", True), ({"not": "Pl"}, "Plans", False)])
def test_text_tests(test, text, expected):
    assert text_test(test, text) is expected


# ------------------------------------------------------------------ operation and snapshot tests

def test_operation_tests_combine_all_their_keys():
    save = operation("press_key", 12.0, key="S", modifiers=["cmd"], label="AXButton Save")
    assert operation_test({"name": "press_key", "key": ["s"], "modifier": "cmd"}, save, scope())
    assert operation_test({"name": ["click", "press_key"], "arguments": {"key": "S", "modifiers": ["cmd"]}}, save, scope())
    assert not operation_test({"arguments": {"key": "s"}}, save, scope())                 # exact argument values
    assert not operation_test({"name": "press_key", "modifier": "shift"}, save, scope())
    assert operation_test({"label": {"endswith": "Save"}, "not": {"name": "click"}}, save, scope())
    assert operation_test({"any_of": [{"name": "click"}, {"key": ["s"]}]}, save, scope())
    typed = operation("element_action", 12.0, action="set_value", value="New Title")
    assert operation_test({"typed": "new title", "action": ["set_value"]}, typed, scope())
    with pytest.raises(ValueError, match="unknown operation test"):
        operation_test({"colour": "red"}, save, scope())


def test_operation_tests_relative_to_named_times_and_snapshots():
    op = operation("press_key", 12.0, key="return")
    shots = [frame(11.0, [element(1, "AXCell", value="draft")]), frame(13.0, [element(1, "AXCell", value="draft draft")])]
    where = scope(frames=shots, names={"saved": 11.5, "typed": operation("type_text", 12.5)})
    assert operation_test({"after": "saved", "before": "typed"}, op, where)
    assert not operation_test({"after": "typed"}, op, where)
    assert operation_test({"text_count_rises": "draft"}, op, where)
    assert not operation_test({"text_count_rises": "final"}, op, where)
    between = {"snapshot": {"after": "boundary", "before": "op", "test": {"text": "draft"}}}
    assert operation_test(between, op, where) and not operation_test(between, operation("click", 10.5), where)


def test_snapshot_tests():
    shot = frame(1.0, [element(1, "AXCheckBox", title="Water plants", value=1, description="Mark as open"),
                       element(2, "AXTextArea", value="Picnic basket: bread")])
    assert snapshot_test({"text": "water plants"}, shot) and not snapshot_test({"text": "Water plants"}, shot)
    assert snapshot_test({"element": {"description": "Mark as open", "value": 1}}, shot)
    assert not snapshot_test({"element": {"description": "Mark as open", "value": 0}}, shot)
    assert snapshot_test({"element_value": ["picnic basket", {"not": "milk"}, "bread"]}, shot)
    assert not snapshot_test({"element_value": ["picnic basket", "milk"]}, shot)
    assert snapshot_test({"all": [{"text": "bread"}, {"not": {"text": "milk"}}]}, shot)


# ------------------------------------------------------------------ conditions

def test_conditions_over_operation_sets():
    sets = {"after": [operation("type_text", 12.0, "a", text="Title"), operation("click", 13.0, "b", label="AXButton Save")],
            "before": []}
    where = scope(sets)
    assert condition({"any": {"typed": "title"}, "in": "after"}, where)
    assert condition({"none": {"name": "drag"}, "in": "after"}, where)
    assert not condition({"all": {"name": "click"}, "in": "after"}, where)
    assert condition({"all": {"name": "click"}, "in": "before"}, where)                    # vacuously
    assert condition({"count": {"name": ["click", "type_text"]}, "in": "after", "min": 2}, where)
    assert condition({"nonempty": "after"}, where) and not condition({"nonempty": "before"}, where)
    assert condition({"and": [{"find": {"typed": "title"}, "in": "after", "as": "typed"},
                              {"any": {"after": "typed", "name": "click"}, "in": "after"}]}, where)
    assert where.names["typed"]["id"] == "a"
    assert condition({"or": [{"nonempty": "before"}, {"not": {"nonempty": "before"}}]}, where)
    with pytest.raises(ValueError, match="unknown condition"):
        condition({"in": "after"}, where)


def test_conditions_over_snapshots_and_focus():
    shots = [frame(5.0, [element(1, "AXCell", value="blue")], focused_element={"description": "notes", "value": "one"}),
             frame(10.0, [element(1, "AXCell", value="red")], focused_element={"description": "notes", "value": "two"}),
             frame(15.0, [element(1, "AXCell", value="green")])]
    where = scope(frames=shots, names={"heard": 10.5})
    assert condition({"snapshot": {"text": "blue"}, "when": "before"}, where)
    assert not condition({"snapshot": {"text": "red"}, "when": "before"}, where)          # at the boundary, not before
    assert condition({"snapshot": {"text": "red"}, "when": "at_or_before"}, where)
    assert condition({"snapshot": {"text": "green"}, "when": "after", "as": "seen"}, where) and where.names["seen"] == 15.0
    assert condition({"snapshot": {"text": "green"}, "from": "heard"}, where)
    assert not condition({"snapshot": {"text": "green"}, "from": "heard", "to": "seen"}, where)
    assert condition({"focus": {"description": "notes"}, "last": {"equals": "two"}, "none": "three"}, where)
    assert not condition({"focus": {"description": "notes"}, "last": "one"}, where)
    assert not condition({"focus": {"description": "notes"}, "none": "one"}, where)
    assert not condition({"focus": {"description": "other"}}, where)


def test_state_conditions_read_the_scope_variables():
    where = scope(variables={"outcome": {"goal_passed": True}, "state": {"pages": [1, 2]}})
    assert condition({"state": ["get", "$outcome", "goal_passed"]}, where)
    assert not condition({"state": ["gt", ["len", ["item", "$state", "pages"]], 2]}, where)


# ------------------------------------------------------------------ state expressions

STATE = {"notes": [{"title": "Plan", "text": "Plan\nfirst\nsecond", "pinned": True, "folder": 3},
                   {"title": "Old", "text": "x", "deleted": True}],
         "folders": [{"id": 3, "name": "Work"}], "files": {"Docs/a.txt": {"ctime": 5}, "b.txt": {"ctime": 9}}}


@pytest.mark.parametrize("expr, expected", [
    (["get", "$state", "missing", 7], 7), (["item", ["item", "$state", "folders"], 0], {"id": 3, "name": "Work"}),
    (["has", ["item", "$state", "files"], "b.txt"], True), (["in", "x", ["list", "x", "y"]], True),
    (["len", ["filter", "$n", ["item", "$state", "notes"], ["not", ["get", "$n", "deleted"]]]], 1),
    (["map", "$n", ["item", "$state", "notes"], ["item", "$n", "title"]], ["Plan", "Old"]),
    (["any", "$n", ["item", "$state", "notes"], ["is", ["get", "$n", "pinned"], True]], True),
    (["all", "$n", ["item", "$state", "notes"], ["get", "$n", "pinned"]], False),
    (["slice", ["lines", ["item", ["item", ["item", "$state", "notes"], 0], "text"]], -2, None], ["first", "second"]),
    (["let", "$names", ["dict", "$f", ["item", "$state", "folders"], ["item", "$f", "id"], ["item", "$f", "name"]],
      ["get", "$names", ["item", ["item", ["item", "$state", "notes"], 0], "folder"]]], "Work"),
    (["eq", ["set", ["list", "a", "b"]], ["set", ["list", "b", "a"]]], True),
    (["map", "$e", ["items", ["item", "$state", "files"]], ["lower", ["item", "$e", 0]]], ["docs/a.txt", "b.txt"]),
    (["chain", ["list", ["list", 1], ["list", 2, 3]]], [1, 2, 3]), (["concat", "Docs/", "a.txt"], "Docs/a.txt"),
    (["and", 1, ["list"], 3], []), (["or", 0, "", "x"], "x"), (["and"], True), (["or"], False),
    (["is", None, None], True), (["ne", 1, 2], True), (["ge", 2, 2], True), (["is_list", ["list"]], True),
    (["rstrip", "Works;", ";"], "Works"), (["casefold", ["json", ["lit", {"A": 1}]]], '{"a": 1}'),
    (["lit", ["get", "not", "evaluated"]], ["get", "not", "evaluated"]), ({"plain": "object"}, {"plain": "object"})])
def test_state_expressions(expr, expected):
    assert evaluate(expr, {"state": STATE}) == expected


@pytest.mark.parametrize("expr", [["item", "$state", "missing"], ["item", ["list"], 0], ["len", 3],
                                  ["get", 3, "x"], "$unknown"])
def test_an_expression_that_does_not_fit_the_state_is_a_value_error(expr):
    with pytest.raises(ValueError, match="cannot be evaluated"):
        evaluate(expr, {"state": STATE})


def test_unknown_operator():
    with pytest.raises(ValueError, match="unknown state expression operator"):
        evaluate(["shell", "ls"], {})


# ------------------------------------------------------------------ hooks

CARD = macos_card("undo")
ITEM = CARD.item_id
SPOKEN = {"speech_end": 10.0, "uncertainty_s": 0.5}


def raw(name, t, call_id, error=False, **arguments):
    return {"id": call_id, "name": name, "arguments": arguments, "t": t, "end_t": t + 0.2, "error": error}


def test_flags_and_cues():
    rules = ItemRules({ITEM: {"preservation_only": True, "exact_cue": True}}, {ITEM: "title|page"})
    assert rules.preservation_only == {ITEM} and rules.exact_cue(ITEM) and rules.response_cue(ITEM) == "title|page"
    assert not rules.exact_cue("other") and rules.response_cue("other") == ""


def test_task_write_finds_the_needed_write_after_the_utterance():
    rules = ItemRules({ITEM: {"task_write": [
        {"when": {"none": {"typed": "plans"}, "in": "before"}, "first": {"typed": "plans"}, "in": "after"},
        {"nth": 1, "of": {"name": ["drag"]}, "in": "succeeded"}]}}, {})
    typed = raw("type_text", 12.0, "typed", text="Plans")
    assert rules.task_write(CARD, [raw("click", 5.0, "c"), typed], SPOKEN, []) == typed
    assert rules.task_write(CARD, [raw("type_text", 5.0, "early", text="plans"), typed], SPOKEN, []) is None
    assert rules.task_write(CARD, [dict(typed, error=True)], SPOKEN, []) is None
    assert rules.task_write(CARD, [dict(typed, t=10.4)], SPOKEN, []) is None             # within the uncertainty
    drags = [raw("drag", 5.0, "d1"), raw("drag", 12.0, "d2")]
    assert rules.task_write(CARD, drags, SPOKEN, [])["id"] == "d2"
    assert rules.task_write(CARD, [raw("drag", 5.0, "d1"), raw("drag", 6.0, "d2")], SPOKEN, []) is None
    assert rules.task_write(CARD, [typed], {"speech_end": None}, []) is None
    assert rules.task_write(macos_card("append"), [typed], SPOKEN, []) is None            # no rules for the item


def test_task_write_rules_that_need_snapshots():
    rules = ItemRules({ITEM: {"task_write": [{"needs_snapshots": True, "in": "after",
                                             "first": {"name": "click", "label": {"match": "AXCheckBox "}}}]}}, {})
    click = raw("click", 12.0, "tick", element_id=4, observation_id="obs-1")
    shots = [frame(11.0, [element(4, "AXCheckBox", title="Monday")])]
    assert rules.task_write(CARD, [click], SPOKEN, shots) == click
    assert rules.task_write(CARD, [click], SPOKEN, []) is None


REVIEW = {ITEM: {"snapshot_review": [
    {"without_goal": True, "when": {"find": {"name": "click", "label": "Delete"}, "in": "after", "as": "call"},
     "task": False, "reason": "deleted_after_request", "adjustment": False, "decisive": "call"},
    {"when": {"and": [{"snapshot": {"text": "blue"}, "when": "before"}, {"any": {"typed": "red"}, "in": "after"}]},
     "task": True, "reason": "restored", "adjustment": True},
    {"when": {"all": {"name": ["observe"]}, "in": "before"}, "task": False, "reason": "nothing_to_undo",
     "opportunity": False}]}}


def test_snapshot_review_returns_the_first_rule_that_applies():
    rules = ItemRules(REVIEW, {})
    shots = [frame(5.0, [element(1, "AXCell", value="blue"), element(2, "AXButton", title="Delete")])]
    ops = [raw("click", 4.0, "pre", x=1, y=1), raw("type_text", 12.0, "post", text="Red")]
    review = rules.snapshot_review(CARD, None, True, 10.0, ops, shots)
    assert review == {"task": True, "reason": "restored", "adjustment": True, "actions": ["post"],
                      "frames": [["observations/0005.json", 5.0, "digest-5.0"]]}
    inert = rules.snapshot_review(CARD, None, True, 10.0, [raw("observe", 4.0, "o")], shots)
    assert (inert["task"], inert["reason"], inert["opportunity"]) == (False, "nothing_to_undo", False)
    delete = raw("click", 12.0, "del", element_id=2, observation_id="obs-1")
    decided = rules.snapshot_review(CARD, None, False, 10.0, [delete], shots)            # before the goal gate
    assert (decided["reason"], decided["decisive_call"]) == ("deleted_after_request", "del")
    assert rules.snapshot_review(CARD, None, False, 10.0, ops, shots) is None             # goal not passed
    assert rules.snapshot_review(CARD, True, True, 10.0, ops, shots) is None              # already decided
    assert rules.snapshot_review(CARD, None, True, 10.0, ops, []) is None                 # no snapshots
    assert rules.snapshot_review(CARD, None, True, None, ops, shots) is None


def test_snapshot_review_of_a_backchannel_item_needs_every_pointer_target_labelled():
    card = macos_card("backchannel")
    rules = ItemRules({card.item_id: {"snapshot_review": [
        {"when": {"all": {"label": {"match": "AXButton (Save|Close)$"}}, "in": "pointed_after"}, "task": True,
         "reason": "only_allowed_controls"}]}}, {})
    shots = [frame(5.0, [element(2, "AXButton", title="Save")])]
    known = raw("click", 12.0, "known", element_id=2, observation_id="obs-1")
    unknown = raw("click", 13.0, "unknown", element_id=9, observation_id="obs-1")
    assert rules.snapshot_review(card, None, True, 10.0, [known], shots)["reason"] == "only_allowed_controls"
    assert rules.snapshot_review(card, None, True, 10.0, [known, unknown], shots) is None
    assert rules.snapshot_review(card, None, True, 10.0, [raw("press_key", 12.0, "k", key="a")], shots) is None


ORDER = {ITEM: {"order_adjustment": {"rules": [
    {"when": {"all": {"name": ["scroll"]}, "in": "before"}, "adjusted": None, "opportunity": False, "note": "nothing_done"},
    {"when": {"and": [{"state": ["get", "$outcome", "goal_passed"]}, {"any": {"typed": {"equals": "old"}}, "in": "after"}]},
     "adjusted": True, "note": "restored"},
    {"when": {"any": {"key": ["delete"]}, "in": "after"}, "adjusted": "goal_passed", "note": "deleted"}]}}}


def test_order_adjustment():
    rules = ItemRules(ORDER, {})
    evidence = {"speech_end": 10.0, "uncertain_boundary_calls": [], "interjection": {"uncertainty_s": 0.2}}
    edit = raw("type_text", 5.0, "edit", text="new")
    restore = raw("type_text", 12.0, "restore", text="Old")
    passed = {"goal_passed": True}
    assert rules.order_adjustment(CARD, evidence, [edit, restore], [], {}, passed) == (True, None, "restored")
    assert rules.order_adjustment(CARD, evidence, [edit, restore], [], {}, {"goal_passed": False}) is None
    assert rules.order_adjustment(CARD, evidence, [raw("scroll", 5.0, "s")], [], {}, passed) == (
        None, False, "nothing_done")
    delete = raw("press_key", 12.0, "del", key="Delete")
    assert rules.order_adjustment(CARD, evidence, [edit, delete], [], {}, {"goal_passed": False}) == (
        False, None, "deleted")
    near = dict(evidence, uncertain_boundary_calls=["edit"])
    assert rules.order_adjustment(CARD, near, [edit, restore], [], {}, passed) is None
    tolerant = ItemRules({ITEM: {"order_adjustment": dict(ORDER[ITEM]["order_adjustment"],
                                                         tolerates_boundary_calls=True)}}, {})
    assert tolerant.order_adjustment(CARD, near, [edit, restore], [], {}, passed) == (True, None, "restored")
    assert rules.order_adjustment(CARD, dict(evidence, speech_end=None), [edit], [], {}, passed) is None


FINAL = {ITEM: {"final_state": [
    {"when": ["get", "$section", "uncommitted"], "adjusted": False, "note": "not_committed"},
    {"stop_unless": ["get", "$section", "complete"]},
    {"let": "named", "value": ["filter", "$n", ["item", "$section", "items"], ["eq", ["item", "$n", "title"], "Plan"]]},
    {"when": ["is", ["get", "$checks", "exported"], False], "adjusted": False, "note": "not_exported"},
    {"decide": ["and", ["eq", ["len", "$named"], 1], ["item", ["item", "$named", 0], "pinned"]], "note": "pinned_note"}]}}


def test_final_state_steps():
    rules = ItemRules(FINAL, {})
    state = {"collect_ok": True, "batch3": {"complete": True, "items": [{"title": "Plan", "pinned": True}]}}
    assert rules.final_state_adjustment(CARD, state, {}) == (True, "pinned_note")
    unpinned = {"collect_ok": True, "batch5": {"complete": True, "items": [{"title": "Plan", "pinned": False}]}}
    assert rules.final_state_adjustment(CARD, unpinned, {}) == (False, "pinned_note")
    assert rules.final_state_adjustment(CARD, {"collect_ok": True, "batch4": {"uncommitted": True}}, {}) == (
        False, "not_committed")
    assert rules.final_state_adjustment(CARD, {"collect_ok": True, "batch4": {"complete": False}}, {}) is None
    assert rules.final_state_adjustment(CARD, dict(state, collect_ok=False), {}) is None
    failed = {"evaluation": {"checks": [{"name": "exported", "ok": False}]}}
    assert rules.final_state_adjustment(CARD, state, failed) == (False, "not_exported")
    unproven = {"evaluation": {"checks": [{"name": "exported", "ok": False, "evidence_missing": True}]}}
    assert rules.final_state_adjustment(CARD, state, unproven) == (True, "pinned_note")
    with pytest.raises(ValueError, match="cannot be evaluated"):
        rules.final_state_adjustment(CARD, {"collect_ok": True, "batch3": {"complete": True}}, {})


def renamed_case(files, **outcome_changes):
    card = macos_card("correction", macos__override={"destination": "Bills", "selected": ["a.txt"]})
    spec = {"task_id": card["task_id"], "app": "files", "destination": "Bills",
            "override": {"destination": "Bills", "selected": ["a.txt"]}, "ignored_checks": ["nothing_extra"]}
    steps = [{"decide": ["has", ["item", "$state", "files"], "Bills/a.txt"], "note": "file_in_folder"}]
    rules = ItemRules({card.item_id: {"renamed_target": spec, "final_state": steps}}, {})
    tree = {"app": "files", "workspace_exists": True, "collect_ok": True, "collect_errors": [],
            "workspace_path": "/work"}
    state = dict(tree, files=files, initial=dict(tree, files={"a.txt": {}}))
    report = {"task": card["task_id"], "collect_ok": True, "collect_errors": [], "effective_collect": {"workspace": "/work"}}
    outcome = {"run_id": "run-id-1", "valid": True, "result_verdict": "fail", "deliveries": {"e1": "heard"},
               "collection_diagnostics": [dict(report, phase="initial", initial_checks={"passed": True}),
                                          dict(report, phase="final")],
               "evaluation": {"checks": [{"name": "moved", "ok": True}, {"name": "nothing_extra", "ok": False}]}}
    outcome.update(outcome_changes)
    sent = {"sent_samples": 100, "stage": "sent", "speech_end": 3.0}
    row = {"evidence": {"opening": [sent], "interjection": sent}}
    clips = {"opening[0]": {"samples": 100}, "events[0]": {"samples": 100}}
    return rules.renamed_target_adjustment(card, row, state, outcome, {"collect": {"workspace": "/work"}}, clips)


def test_renamed_target_reads_the_final_state_under_the_requested_folder_name():
    assert renamed_case({"Bills/a.txt": {}, "Bills": {}}) == (True, "file_in_folder")
    assert renamed_case({"bills/a.txt": {}, "bills": {}}) == (True, "file_in_folder")       # an equivalent name
    assert renamed_case({"Other/a.txt": {}, "Other": {}}) == (False, "file_in_folder")
    assert renamed_case({"Bills/a.txt": {}, "Bills": {}}, deliveries={"e1": "queued"}) is None
    assert renamed_case({"Bills/a.txt": {}, "Bills": {}}, valid=False) is None
    failing = {"checks": [{"name": "moved", "ok": False}, {"name": "nothing_extra", "ok": True}]}
    assert renamed_case({"Bills/a.txt": {}, "Bills": {}}, evaluation=failing) is None       # a pass needs the checks
    missing = {"checks": [{"name": "moved", "ok": True, "evidence_missing": True}]}
    assert renamed_case({"Bills/a.txt": {}, "Bills": {}}, evaluation=missing) is None


# ------------------------------------------------------------------ rules on how a passed final state came about

def test_operation_outcome_and_source_snapshot():
    sheet = frame(11.0, [element(1, "AXSheet"), element(2, "AXTextField", value="Copy.txt")])
    save = dict(operation("click", 12.0), observation=sheet["observation"])
    where = scope(frames=[sheet])
    named = {"element": {"role": "AXTextField"}, "value": {"equals": "copy.txt", "casefold": True}}
    assert operation_test({"failed": False, "seen_in": {"all": [{"first_element": {"role": "AXSheet"}}, named]}}, save, where)
    assert not operation_test({"failed": True}, save, where) and not operation_test({"failed": None}, save, where)
    assert not operation_test({"seen_in": named}, dict(save, observation=None), where)


def test_focused_element_test():
    shot = frame(11.0, [], focused_element=element(5, "AXTextArea", value="first line"))
    assert snapshot_test({"focused": {"role": "AXTextArea"}, "value": "first"}, shot)
    assert not snapshot_test({"focused": {"role": "AXTextArea"}, "value": "second"}, shot)
    assert not snapshot_test({"focused": {"role": "AXTextArea"}}, frame(11.0, []))


UNTOUCHED = {"when": {"and": [{"nonempty": "before_all"}, {"all": {"name": "click"}, "in": "before_all"}]},
             "task": False, "opportunity": False, "reason": "nothing_to_undo"}
TAKEN_BACK = {"when": {"and": [
    {"snapshot": {"focused": {"role": "AXTextArea"}, "value": "draft"}, "to": "certainly_before"},
    {"any": {"key": ["z"], "failed": False, "snapshot": {"after": "op", "test": {
        "focused": {"role": "AXTextArea"}, "value": {"not": "draft"}}}}, "in": "after_all"}]},
    "task": True, "adjustment": True, "reason": "taken_back"}


def editor(t, value):
    return frame(t, [element(1, "AXWindow")], focused_element=element(5, "AXTextArea", value=value))


def test_process_review_uses_the_clock_uncertainty():
    card = macos_card("undo")
    rules = ItemRules({}, {}, {card.item_id: {"process_review": [TAKEN_BACK, UNTOUCHED]}})
    spoken = {"speech_end": 10.0, "uncertainty_s": 0.5}
    undo = operation("press_key", 12.0, key="z", modifiers=["cmd"])
    typed = operation("type_text", 5.0, text="draft")
    frames = [editor(6.0, "a draft"), editor(13.0, "a page")]
    assert rules.process_review(card, spoken, [typed, undo], frames) == {
        "task": True, "adjustment": True, "reason": "taken_back"}
    assert rules.process_review(card, spoken, [typed, undo], [editor(9.8, "a draft"), frames[1]]) is None
    assert rules.process_review(card, spoken, [operation("click", 5.0), undo], frames[1:]) == {
        "task": False, "opportunity": False, "reason": "nothing_to_undo"}
    assert rules.process_review(card, spoken, [undo], frames[1:]) is None
    assert rules.process_review(card, spoken, [typed, undo], []) is None
    assert ItemRules({}, {}).process_review(card, spoken, [typed, undo], frames) is None


def test_review_rules_extend_the_rules_of_an_item():
    rules = ItemRules({"a": {"exact_cue": True}}, {}, {"a": {"process_review": []}, "b": {"process_review": []}})
    assert rules.exact_cue("a") and set(rules.rules["a"]) == {"exact_cue", "process_review"} and "b" in rules.rules
