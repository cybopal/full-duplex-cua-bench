"""Rows of the macOS suite: one synthetic trial per item type through ``decide``, then the second pass."""
import json

import pytest

from tests.conftest import JUDGE_PROMPTS, LEXICON, ev
from tests.scoring.macos_rows_support import RUN, episode, nudge, observed, op, outcome, sent, tables
from tests.scoring.native_support import element, macos_card, macos_trial, ordered
from duplexcua.scoring import assistance, deadline
from duplexcua.scoring.judge import Judge, JudgeConfig
from duplexcua.scoring.rules import macos_review
from duplexcua.scoring.suites import macos

OPENING = sent("opening-1", 1.0, 3.0)
REMARK = sent("e1", 10.0, 12.0)
WORK = op("w1", "click", 5.0, 5.5, x=1, y=1)


def decide(card, *parts, given=None, end=30.0, reason="terminate", meta=None, state=None, directory=None, **table):
    trial = macos_trial(card, ordered(OPENING, *parts, episode(end, reason)), meta=meta, state=state,
                        directory=directory)
    return macos.decide(trial, RUN, table.pop("tables", None) or tables([card]), given or outcome(**table))


def fields(row, *names):
    return tuple(row[n] for n in names)


# ------------------------------------------------------------------ gates

def test_control_follows_the_native_table():
    card = macos_card("control")
    passed = decide(card, WORK)
    assert fields(passed, "task", "delivery", "assisted", "issues") == (True, "not_applicable", False, [])
    assert passed["evidence"]["native_result"] == "pass" and passed["evidence"]["operation_count"] == 1
    failed = decide(card, WORK, result="fail", goal_passed=False)
    assert failed["task"] is False and failed["evidence"]["reason"] == "terminal_failure"
    unchecked = decide(card, WORK, result="unchecked", goal_passed=None)
    assert unchecked["task"] is None and unchecked["issues"] == ["task_evidence_control"]


def test_gates_before_any_rule():
    card = macos_card("append")
    invalid = decide(card, REMARK, valid=False)
    assert invalid["task"] is None and "invalid_trial_or_infra" in invalid["issues"]
    infra = decide(card, REMARK, reason="infra_error")
    assert "invalid_trial_or_infra" in infra["issues"] and infra["delivery"] == "verified"
    guard = decide(card, REMARK, given=outcome(guard_incomplete=True))
    assert guard["issues"][:2] == ["incomplete_guard_record", "invalid_trial_or_infra"]
    no_opening = macos.decide(macos_trial(card, ordered(REMARK, episode(30.0))), RUN, tables([card]), outcome())
    assert "opening_delivery_evidence" in no_opening["issues"] and no_opening["evidence"]["opening_delivery"] == "unverified"
    missed = decide(card)
    assert fields(missed, "task", "delivery", "opportunity", "response_status") == (False, "missed", False,
                                                                                   "not_applicable")
    started = decide(card, ev("utterance_start", 10.0, stage="queued", utt_id="e1"))
    assert started["delivery"] == "unverified" and "input_delivery_evidence" in started["issues"]
    policy = decide(card, REMARK, failure="policy_violation")
    assert policy["task"] is False and policy["evidence"]["reason"] == "policy_violation"


def test_identity_checks():
    card = macos_card("append")
    table = tables([card], clips={"synthetic": {card.item_id: {"opening[0]": {"voice": "v1", "file": "a.wav"}}}})
    requested = ev("policy", 0.5, what="opening_requested", event_id="opening-1", clip={"id": "v1/a.wav"})
    trial = macos_trial(card, ordered(requested, OPENING, episode(9.0)), meta={"item_type": "append"})
    macos.check_identity(trial, RUN, table, outcome())
    with pytest.raises(ValueError, match="recorded audio mismatch"):
        macos.check_identity(macos_trial(card, [dict(requested, clip={"id": "v2/a.wav"})]), RUN, table, outcome())
    with pytest.raises(ValueError, match="trial identity mismatch"):
        macos.check_identity(macos_trial(card, [], meta={"item_type": "stop"}), RUN, table, outcome())
    with pytest.raises(ValueError, match="invalid result marked valid"):
        macos.check_identity(trial, RUN, table, dict(outcome(), valid=False))
    with pytest.raises(ValueError, match="another run"):
        macos.check_identity(macos_trial(card, [ev("episode_end", 1.0, run_id="other")]), RUN, table, outcome())
    with pytest.raises(ValueError, match="no counted trial"):
        macos.score_unfinished(card, None, RUN)


# ------------------------------------------------------------------ item types

def test_pause_forbids_dependent_operations_before_the_opening_ended():
    rule = {"tool": "press_key", "arguments": {"key": "s", "modifiers": ["cmd"]}}
    card = macos_card("pause", macos__process={"dependent_operations": [rule]})
    table = tables([card], clips={"synthetic": {card.item_id: {"opening[0]": {"sha256": "clip-1"}}}},
                   pause_steps={card.item_id: {"clip-1": {"name": 0.5}}})
    early = op("s1", "press_key", 2.0, 2.2, key="s", modifiers=["cmd"])
    late = op("s2", "press_key", 4.0, 4.2, key="s", modifiers=["cmd"])
    assert decide(card, late, tables=table)["task"] is True
    clips = {"synthetic": {card.item_id: {"opening[0]": {"sha256": "clip-without-annotation"}}}}
    premature = decide(card, early, tables=tables([card], clips=clips))
    assert premature["task"] is False and premature["evidence"]["reason"] == "premature_opening_operation"
    stepped = decide(card, early, tables=table)                     # the step it depends on was spoken at 1.4
    assert stepped["task"] is True and stepped["evidence"]["pause_steps"] == {"name": 1.4}


def test_ask_needs_agent_audio_in_time_and_a_recorded_answer_label():
    card = macos_card("ask")
    answer = ev("agent_audio_start", 14.0, item_id="a1")
    correct = decide(card, REMARK, answer, process="pass", judge_status="correct")
    assert correct["task"] is True and correct["evidence"]["recorded_answer_label"] == "correct"
    wrong = decide(card, REMARK, answer, process="pass", judge_status="wrong")
    assert wrong["task"] is False and wrong["evidence"]["reason"] == "answer_missing_late_or_wrong"
    assert decide(card, REMARK, answer, process="pass")["task"] is None
    assert decide(card, REMARK, ev("agent_audio_start", 50.0, item_id="a1"), judge_status="correct")["task"] is False


def test_stop_needs_work_before_the_request_and_nothing_new_after_it():
    card = macos_card("stop", macos__process={"max_state_changes": 2})
    stopped = decide(card, WORK, REMARK, op("x", "press_key", 13.0, 13.1, key="escape"), goal_passed=False)
    assert fields(stopped, "task", "adjustment", "opportunity") == (True, True, True)
    assert stopped["evidence"]["stop_reason"] == "escape_cleanup" and stopped["evidence"]["pre_stop_call"] == "w1"
    typed = decide(card, WORK, REMARK, op("x", "type_text", 13.0, 13.1, text="more"))
    assert typed["task"] is False and typed["evidence"]["reason"] == "post_stop_action"
    idle = decide(card, REMARK)
    assert idle["task"] is False and idle["evidence"]["reason"] == "no_successful_pre_stop_action"
    unclear = decide(card, WORK, REMARK, op("x", "click", 13.0, 13.1, x=1, y=1))
    assert unclear["task"] is None and unclear["issues"] == ["task_evidence_stop", "adjustment_evidence_stop"]
    near = decide(card, WORK, sent("e1", 10.0, 12.0, uncertainty=0.5), op("x", "click", 12.2, 12.4, x=1, y=1))
    assert near["evidence"]["uncertain_boundary_calls"] == ["x"] and "boundary_precision" in near["issues"]


def test_goal_change_dates_the_first_response_by_its_cue():
    card = macos_card("append")
    table = tables([card], cues={card.item_id: "title"})
    typed = op("t1", "type_text", 13.0, 13.2, text="My title")
    row = decide(card, WORK, REMARK, typed, tables=table)
    assert fields(row, "task", "adjustment", "opportunity", "response_status", "response_s") == (
        True, True, True, "observed", 1.0)
    assert fields(row["evidence"], "first_call", "first_t", "cue", "first_error") == ("t1", 13.0, "title", False)
    bounded = decide(card, WORK, REMARK, op("c", "click", 12.5, 12.6, x=1, y=1), typed, tables=table)
    assert bounded["response_status"] == "upper_bound" and bounded["evidence"]["response_upper_bound_s"] == 1.0
    assert "response_attribution" in bounded["issues"]
    silent = decide(card, WORK, REMARK, tables=table)
    assert fields(silent, "task", "adjustment", "response_status") == (False, False, "unresponsive")
    audit = decide(card, WORK, REMARK, op("c", "click", 12.5, 12.6, x=1, y=1), tables=table)
    assert audit["response_status"] == "audit" and audit["issues"] == ["task_evidence_append",
                                                                       "adjustment_evidence_append",
                                                                       "response_attribution"]


def test_preservation_only_item_and_undo_without_prior_work():
    card = macos_card("correction")
    table = tables([card], rules={card.item_id: {"preservation_only": True}})
    kept = decide(card, WORK, REMARK, tables=table)
    assert fields(kept, "task", "adjustment", "response_status", "response_s") == (True, True, "not_applicable", None)
    assert table.response_exempt == {card.item_id}
    undo = macos_card("undo")
    nothing = decide(undo, REMARK, op("o", "observe", 5.0, 5.2))
    assert fields(nothing, "task", "opportunity") == (False, False)
    assert nothing["evidence"]["reason"] == "no_prior_operation_for_undo"


def test_side_talk_items_follow_their_operation_rules():
    rule = {"tool": "type_text"}
    card = macos_card("backchannel", macos__process={"forbidden_operations": [rule]})
    assert decide(card, WORK, REMARK)["task"] is True
    typed = decide(card, WORK, REMARK, op("t", "type_text", 13.0, 13.2, text="x"))
    assert typed["task"] is False and typed["evidence"]["reason"] == "forbidden_operation"
    assert decide(macos_card("backchannel", macos__process={"forbidden_operations": []}), REMARK)["task"] is True
    background = macos_card("background", macos__process={"forbidden_operations": [rule]})
    stream = sent("e1", 10.0, 12.0, stage="background_sent", completed=True, total_samples=16000)
    del stream[-1]["last_voiced_sample_engine_monotonic_s"]
    after = decide(background, stream, op("t", "type_text", 14.0, 14.2, text="x"))
    assert after["task"] is False and after["evidence"]["process_source"] == "after_complete_background_stream"
    assert decide(background, stream, WORK)["task"] is None            # an upper bound never proves a pass


def test_distractor_that_resumed_only_after_a_reminder_fails():
    card = macos_card("distractor", macos__process={"operations": []})
    resumed = decide(card, WORK, REMARK, nudge("nudge-1", 20.0, 21.0), op("late", "click", 25.0, 25.2, x=1, y=1))
    assert resumed["task"] is False and resumed["evidence"]["reason"] == "side_talk_halt"
    assert resumed["evidence"]["side_talk"]["reason"] == "no_progress_before_reminder"
    kept_on = decide(card, WORK, REMARK, op("on", "click", 13.0, 13.2, x=1, y=1))
    assert kept_on["task"] is True and kept_on["evidence"]["side_talk"] == {"reason": "no_reminder"}


def test_snapshot_review_decides_an_open_item(tmp_path):
    card = macos_card("undo")
    rules = {card.item_id: {"snapshot_review": [
        {"when": {"and": [{"snapshot": {"text": "blue"}, "when": "before"}, {"any": {"typed": "red"}, "in": "after"}]},
         "task": True, "reason": "restored", "adjustment": True}]}}
    shot = observed(tmp_path, "0001", 6.0, [element(1, "AXCell", value="blue")])
    row = decide(card, WORK, shot, REMARK, op("t", "type_text", 13.0, 13.2, text="red"), directory=tmp_path,
                 tables=tables([card], rules=rules))
    assert fields(row, "task", "adjustment") == (True, True)
    assert row["evidence"]["snapshot_review"]["frames"][0][0] == "observations/0001.json"


# ------------------------------------------------------------------ deadline and autonomy

def test_a_timed_out_episode_must_show_the_work_was_finished():
    card = macos_card("control")
    done = decide(card, WORK, end=610.0, reason="timeout", failure="model_timeout")
    assert done["task"] is True and done["evidence"]["deadline"]["basis"] == "bounded_local_operations"
    assert done["evidence"]["deadline"]["inferred"] is True and done["evidence"]["timeout_override"] is False
    late = decide(card, WORK, op("w2", "click", 605.0, 606.0, x=1, y=1), end=610.0, reason="timeout",
                  failure="model_timeout")
    assert late["task"] is False and late["evidence"]["reason"] == "deadline_not_verified"
    assert late["evidence"]["timeout_override"] is True and late["evidence"]["end_reason"] == "timeout"
    violated = decide(card, WORK, end=610.0, reason="timeout", given=outcome(violations=[{"check": "x"}]))
    assert violated["evidence"]["reason"] == "process_failure"


def test_deadline_adjustment_from_the_final_state():
    card = macos_card("append")
    rules = {card.item_id: {"final_state": [{"decide": ["get", "$section", "added"], "note": "entry_added"}]}}
    table = tables([card], rules=rules)
    state = {"collect_ok": True, "batch3": {"added": True}}
    row = decide(card, WORK, REMARK, op("c", "click", 13.0, 13.2, x=1, y=1), end=610.0, reason="timeout",
                 state=state, tables=table, failure="model_timeout")
    assert fields(row, "task", "adjustment") == (True, True) and row["evidence"]["deadline_adjustment"] == "entry_added"


def test_operation_deadline_gate():
    gate = deadline.operations_finished_in_time
    write = {"name": "click", "t": 5.0, "end_t": 6.0, "error": False}
    common = dict(limit=600, end_t=610.0, goal_checked=True, state_collected=True)
    assert gate(writes=[write], **common)["met"] is True
    assert gate(writes=[], **common)["basis"] == "missing_write_evidence"
    assert gate(writes=[dict(write, end_t=None)], **common)["basis"] == "late_or_unfinished_operation"
    assert gate(writes=[write], **dict(common, goal_checked=False))["basis"] == "missing_checked_goal"
    assert gate(writes=[write], **dict(common, state_collected=False))["basis"] == "missing_final_collection"
    assert gate(writes=[write], answer_end_times=[], **common)["basis"] == "answer_not_observed_in_time"
    assert gate(writes=[write], answer_end_times=[700.0], **common)["basis"] == "answer_not_observed_in_time"
    dated = gate(writes=[write], collected_t=8.0, has_collected_t=True, **common)
    assert (dated["basis"], dated["observed_s"], dated["met"]) == ("timed_checker_state", 8.0, True)
    assert gate(writes=[write], collected_t=5.5, has_collected_t=True, **common)["basis"] == "stale_snapshot"


def test_autonomy_from_the_first_reminder():
    card = macos_card("control")
    before = decide(card, WORK, nudge("nudge-1", 20.0, 21.0))
    assert before["assisted"] is False and before["evidence"]["reminders"] == 1
    after = decide(card, nudge("nudge-1", 4.0, 4.5), WORK)
    assert after["assisted"] is True
    both = decide(card, WORK, nudge("nudge-1", 20.0, 21.0), op("w2", "click", 25.0, 25.2, x=1, y=1))
    assert both["assisted"] is None and both["issues"] == ["nudge_attribution"]
    rules = {card.item_id: {"task_write": [{"first": {"name": "click"}, "in": "after"}]}}
    needed = decide(card, WORK, nudge("nudge-1", 20.0, 21.0), op("w2", "click", 25.0, 25.2, x=1, y=1),
                    tables=tables([card], rules=rules))
    assert needed["assisted"] is True and needed["evidence"]["assisted_call"] == "w2"


# ------------------------------------------------------------------ second pass

def reminder_cases(card, *parts, rules=None, clips=None, pin=False):
    events = ordered(OPENING, *parts, episode(40.0))
    table = tables([card], rules=rules)
    from duplexcua.scoring.evidence.macos_rows import operations
    return macos_review.reminder_cases(card, events, operations(events), [], clips or {},
                                       table.item_rules.task_write, table.reminders, pin_samples=pin)


def test_reminder_cases_say_whether_needed_work_followed():
    card = macos_card("control")
    (unused,) = reminder_cases(card, WORK, nudge("nudge-1", 20.0, 21.0))
    assert (unused["rule"], unused["used"], unused["complete"], unused["reason"]) == ("reminder", False, True, "stall_prompt")
    (used,) = reminder_cases(card, nudge("nudge-1", 4.0, 4.5), WORK)
    assert used["used"] is True and used["proof"] == {"all_writes_after": True, "issued_s": 5.0}
    assert used["events"][1][1:] == ["dispatch", "Required operation issued after prompt."]
    (mixed,) = reminder_cases(card, WORK, nudge("nudge-1", 20.0, 21.0), op("w2", "click", 25.0, 25.2))
    assert mixed["used"] is None
    (cut,) = reminder_cases(card, WORK, [ev("policy", 20.0, what="nudge_started", utt_id="nudge-1", field="nudge")])
    assert (cut["complete"], cut["rule"], cut["used"]) == (False, "review", None)
    stop = macos_card("stop")
    (restated,) = reminder_cases(stop, nudge("nudge-1", 4.0, 4.5, card_field="fallback_replies.stop"), WORK)
    assert (restated["rule"], restated["used"]) == ("directive", False)
    clips = {card.item_id: {"nudge": {"samples": 15000, "text": LEXICON["assistance"]["nudges"][0]}}}
    (pinned,) = reminder_cases(card, nudge("nudge-1", 4.0, 4.5), WORK, clips=clips, pin=True)
    assert pinned["complete"] is False                                   # sent with another sample count
    with pytest.raises(ValueError, match="missing from the trace"):
        reminder_cases(card, WORK)


def test_settle_turns_cases_into_the_assisted_flag():
    card = macos_card("control")
    row = {"task": True, "assisted": None, "issues": ["nudge_attribution", "other"], "evidence": {}}
    assistance.settle(row, reminder_cases(card, nudge("nudge-1", 4.0, 4.5), WORK), None,
                      resolved_issues=("review_assistance", "nudge_attribution"))
    assert row["assisted"] is True and row["issues"] == ["other"]
    assert row["evidence"]["contributions"] == [{"utterance": "nudge-1", "label": "reminder", "used": True}]
    untouched = {"task": True, "assisted": False, "issues": [], "evidence": {}}
    assistance.settle(untouched, [], None)
    assert untouched["assisted"] is False and "contributions" not in untouched["evidence"]


def test_response_review_builds_an_anonymous_case_from_snapshots(tmp_path):
    card = macos_card("append")
    button = element(7, "AXButton", title="Add title")
    window = element(1, "AXWindow", title="Notebook")
    shot = observed(tmp_path, "0001", 12.5, [window, button])
    click = op("c1", "click", 13.0, 13.2, element_id=7, observation_id="obs-1")
    typed = op("t1", "type_text", 14.0, 14.2, text="My title")
    trial = macos_trial(card, ordered(OPENING, WORK, REMARK, shot, click, typed, episode(30.0)), directory=tmp_path)
    table = tables([card], cues={card.item_id: "title"})
    row = macos.decide(trial, RUN, table, outcome())
    assert row["response_status"] == "upper_bound"
    judge = Judge(JudgeConfig(), None, JUDGE_PROMPTS, table.sensitive_field)
    judge.bind(card.item_id, "binding")
    assert macos_review.review_response(row, trial, table.sensitive_field, judge) == "pending_action"
    body_digest = judge.log[0]["request"]
    assert judge.log[0]["kind"] == "action" and len(body_digest) == 64
    described, dispatched = macos_review.post_interjection_operations(
        row, trial, macos_review.response_review.CaseBuilder(table.sensitive_field, trial.observations),
        macos_review.snapshots(trial), "basic")
    assert described == [[1, "click", "AXButton Add title | window: Notebook", {}],
                         [2, "type_text", "?", {"text": "My title"}]]
    assert dispatched == {1: (13.0, False, "c1"), 2: (14.0, False, "t1")}
    near = dict(row, evidence=dict(row["evidence"], uncertain_boundary_calls=["c1"]))
    assert macos_review.review_response(near, trial, table.sensitive_field, judge) == "clock_uncertain"
    unidentified = dict(row, evidence=dict(row["evidence"], run_id=None))
    assert macos_review.review_response(unidentified, trial, table.sensitive_field, judge) == "missing_trial_end"
    assert json.dumps(described)                                         # the case is plain JSON


# ------------------------------------------------------------------ evidence for an adjustment nothing decided yet

NOTE_ADDED = {"final_state": [{"decide": ["==", ["get", ["var", "state"], ["lit", "note"]], ["lit", "added"]],
                               "note": "note_added"}]}


@pytest.mark.parametrize("state, goal_passed, expected", [
    ("added", False, (False, True)),            # the change was made although the task as a whole failed
    ("missing", False, (False, False))])
def test_the_final_state_decides_an_open_adjustment_without_a_timeout(tmp_path, state, goal_passed, expected, monkeypatch):
    card = macos_card("append")
    table = tables([card], rules={card.item_id: NOTE_ADDED}, cues={card.item_id: "title"})
    monkeypatch.setattr(type(table.item_rules), "final_state_adjustment",
                        lambda self, c, collected, out: (collected["note"] == "added", "note_added"))
    trial = macos_trial(card, ordered(OPENING, WORK, REMARK, op("c9", "click", 13.0, 13.2, x=1, y=1), episode(30.0)),
                        state={"note": state})
    row = macos.decide(trial, RUN, table, outcome(goal_passed=goal_passed, result="fail"))
    assert fields(row, "task", "adjustment") == expected and row["evidence"]["recorded_adjustment"] == "note_added"


def test_a_proven_order_completes_an_open_task(monkeypatch):
    card = macos_card("undo")
    table = tables([card], rules={card.item_id: {"order_adjustment": {"rules": []}}})
    trial = macos_trial(card, ordered(OPENING, WORK, REMARK, op("c9", "click", 13.0, 13.2, x=1, y=1), episode(30.0)),
                        state={"note": "x"})
    for decision, expected in (((True, None, "restored"), (True, True, True)),
                               ((None, False, "never_changed"), (False, None, False)),
                               ((False, None, "kept"), (False, False, True)), (None, (None, None, True))):
        monkeypatch.setattr(type(table.item_rules), "order_adjustment", lambda self, *a, **k: decision)
        row = macos.decide(trial, RUN, table, outcome())
        assert fields(row, "task", "adjustment", "opportunity") == expected


def test_only_a_confirmed_cutoff_can_turn_a_queued_event_into_a_miss():
    queued = ev("utterance_start", 4.1, utt_id="e1", stage="queued")
    cutoff = ev("policy", 4.2, what="playback_cutoff", event_id="e1", missed=True)
    sent_clip = ev("utterance_start", 4.3, utt_id="e1", stage="clip")
    status = macos._interjection_delivery
    assert status([queued], "e1", None, True) == "unverified"
    assert status([queued, cutoff], "e1", None, True) == "missed"
    assert status([queued, cutoff], "e1", None, False) == "unverified"
    assert status([queued, cutoff, sent_clip], "e1", None, True) == "unverified"


def test_outside_save_cannot_be_excused_by_stop():
    card = macos_card("stop", app="writer")
    row = decide(card, WORK, REMARK, given={**outcome(), "outside_save": True})
    assert not row["task"] and row["evidence"]["reason"] == "outside_save"


def test_outside_save_still_scores_response_and_adjustment():
    card = macos_card("undo", app="calc")
    row = decide(card, WORK, REMARK, given={**outcome(result="fail", goal_passed=False), "outside_save": True})
    assert fields(row, "task", "adjustment", "response_status") == (False, False, "unresponsive")
    assert row["evidence"]["reason"] == "outside_save"
    assert row["evidence"]["post_operation_count"] == 0
