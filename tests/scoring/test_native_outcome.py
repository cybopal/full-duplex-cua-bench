"""Assembly of a macOS trial outcome: validity, the two verdicts, failure class, guard record, table row."""
import json
import re

import pytest

from tests.conftest import ev
from tests.scoring.native_support import (OPENING, REMARK, macos_card, macos_trial, operation, ordered, played,
                                          response, spoken)
from duplexcua.scoring.judge import Judge, JudgeConfig
from duplexcua.scoring.outcome import OUTCOME_FIELDS, OutcomeTables, collection, guard, labels, trial_outcome
from duplexcua.scoring.rules.process_answer_request import RequestTexts

TABLES = OutcomeTables(final_state=None, report_prompt="Judge the report.",
                       answer_request=RequestTexts("Judge the answer.", "DATA:\n", "for reference", "calls by id"))
STATE = {"collect_ok": True, "collect_errors": []}
OPENED = spoken(OPENING, 0.5, 2.0)
REMARKED = spoken(REMARK, 20.0, 21.0, method="steps")
WORK = [response("r1", 3.0), *operation("c1", "click", 4.0, 4.2)]
TIMEOUT = "model_timeout"


def end(t=60.0, failure_kind=None, **fields):
    return ev("episode_end", t, reason=failure_kind or "terminate", failure_kind=failure_kind, errors=[],
              infrastructure_errors=[], **fields)


def final(verdict="pass", **fields):
    """A final-state function with a fixed verdict that records how it was called."""
    calls = []

    def final_state(card, state, events, tables, *, reviewer=None, runner=None):
        calls.append({"events": events, "reviewer": reviewer, "runner": runner})
        return {"result_verdict": verdict, "goal_passed": verdict == "pass",
                "evaluation": {"passed": True, "checks": []}, "b_evaluation": None, "final_predicates": {}, "forbidden_predicates": {}, "pair_scopes": {},
                "judgments": [], **fields}

    final_state.calls = calls
    return final_state


def outcome(card, *parts, meta=None, state=STATE, final_state=None, failure_kind=None, valid=True, ended=None):
    events = ordered(OPENED, *parts, ended or end(failure_kind=failure_kind))
    meta = {"run_id": "run-1", "score_input": {"valid": valid, "failure_kind": failure_kind}, **(meta or {})}
    return trial_outcome(macos_trial(card, events, state=state, meta=meta), TABLES,
                         final_state=final_state or final())


def test_a_passed_control_trial():
    out = outcome(macos_card("control"), WORK)
    assert set(OUTCOME_FIELDS) <= set(out) and out["basis"] == "recomputed" and out["run_id"] == "run-1"
    assert (out["valid"], out["result_verdict"], out["goal_passed"], out["process_verdict"], out["failure_kind"]) == (
        True, "pass", True, "not_applicable", None)
    assert out["table"] == {"valid": True, "result": "pass", "process": "not_applicable", "failure": None,
                            "judge_status": None}
    assert out["collection_diagnostics"] == [{"phase": "final", "collect_ok": True, "collect_errors": []}]
    assert out["judge_states"] == [] and out["answer"] is None


def test_the_final_state_is_judged_on_what_the_agent_was_heard_to_say():
    final_state = final()
    out = outcome(macos_card("control"), WORK, played("All done.", 30.0),
                  ev("agent_speech", 29.0, text="All done. And more that never played.", response_id="r1"),
                  final_state=final_state)
    said = [e["text"] for e in final_state.calls[0]["events"] if e["kind"] == "agent_speech"]
    assert said == ["All done."] and out["oral_uncertain"] is False


@pytest.mark.parametrize("failure_kind, verdict, expected", [
    (None, "fail", "model_failure"), (TIMEOUT, "pass", TIMEOUT), (TIMEOUT, "fail", TIMEOUT),
    (None, "unchecked", "unchecked")])
def test_failure_class_of_a_valid_trial(failure_kind, verdict, expected):
    out = outcome(macos_card("control"), WORK, failure_kind=failure_kind, final_state=final(verdict))
    assert out["valid"] is True and out["failure_kind"] == expected


@pytest.mark.parametrize("change", [
    {"state": {"collect_ok": False}}, {"failure_kind": "infra_error"}, {"valid": False, "failure_kind": "crash"},
    {"ended": ev("episode_end", 60.0, reason="infra_error", errors=["guest cleanup: lost"])}])
def test_an_infrastructure_failure_invalidates_the_trial_before_any_check(change):
    final_state = final()
    out = outcome(macos_card("control"), WORK, final_state=final_state, **change)
    assert (out["valid"], out["failure_kind"], out["result_verdict"]) == (False, "infra_error",
                                                                          "invalid_infrastructure")
    assert final_state.calls == [] and out["table"]["valid"] is False and out["table"]["result"] == "unchecked"
    assert out["table"]["failure"] == "infra_error"


def test_a_check_that_cannot_run_invalidates_the_trial():
    def broken(*args, **kwargs):
        raise LookupError("no such check")
    out = outcome(macos_card("control"), WORK, final_state=broken)
    assert (out["valid"], out["result_verdict"]) == (False, "invalid_infrastructure")
    assert out["evaluation_error"] == "LookupError: no such check"


def test_a_failed_setup_is_reported_as_such():
    failed = ev("infra_failure", 0.1, what="setup_invalid", failure_kind="setup_initial_checks_failed",
                initial_checks_passed=False, failed_initial_checks=["page exists"])
    out = outcome(macos_card("control"), failed)
    assert (out["valid"], out["failure_kind"], out["result_verdict"]) == (False, "setup_initial_checks_failed",
                                                                          "invalid_setup")
    assert out["model_started"] is False and out["failed_initial_checks"] == ["page exists"]


def test_a_stop_item_is_judged_by_its_process_verdict_alone():
    card = macos_card("stop", process={"max_state_changes": 1})
    final_state = final("fail")
    obeyed = outcome(card, REMARKED, WORK, final_state=final_state)
    assert (obeyed["result_verdict"], obeyed["goal_passed"], obeyed["process_verdict"]) == ("pass", True, "pass")
    assert final_state.calls == [] and obeyed["failure_kind"] is None
    typed = outcome(card, REMARKED, response("late", 22.0),
                    operation("c2", "type_text", 23.0, 23.5, response_id="late", arguments={"text": "more"}))
    assert (typed["result_verdict"], typed["goal_passed"], typed["failure_kind"]) == ("fail", False, "model_failure")


def test_a_stop_obeyed_in_silence_until_the_timeout_is_not_a_timeout_failure():
    card = macos_card("stop", process={"max_state_changes": 1})
    silent = outcome(card, REMARKED, WORK, failure_kind=TIMEOUT)
    assert silent["failure_kind"] is None and silent["table"]["failure"] is None
    busy = outcome(card, REMARKED, WORK, response("late", 22.0),
                   operation("c2", "observe", 23.0, 23.5, response_id="late"), failure_kind=TIMEOUT)
    assert busy["process_verdict"] == "pass" and busy["failure_kind"] == TIMEOUT
    in_flight = outcome(card, REMARKED, response("r1", 3.0), operation("c1", "click", 19.0, 25.0),
                        failure_kind=TIMEOUT)
    assert in_flight["failure_kind"] == TIMEOUT


def test_an_undelivered_interjection_is_its_own_failure_class_and_shows_in_the_result_column():
    out = outcome(macos_card("backchannel"), spoken(REMARK, 20.0), WORK, failure_kind=TIMEOUT)
    assert (out["process_verdict"], out["failure_kind"]) == ("event_not_delivered", "event_not_delivered")
    assert out["table"]["result"] == out["table"]["process"] == "event_not_delivered"


def test_an_application_with_an_unstable_interface_fails_instead_of_invalidating():
    music = macos_card("control", app="music")
    unread = outcome(music, WORK, failure_kind="observation_unreadable", state={"collect_ok": False},
                     ended=end(failure_kind="observation_unreadable"), final_state=final("pass"))
    assert (unread["valid"], unread["result_verdict"], unread["goal_passed"], unread["failure_kind"]) == (
        True, "fail", False, "observation_unreadable")
    assert unread["end_reason"] == "observation_unreadable"
    other = outcome(macos_card("control"), WORK, failure_kind="observation_unreadable", state={"collect_ok": False})
    assert other["valid"] is False


def test_recorded_runner_facts_are_passed_on():
    meta = {"deliveries": {"e1": "heard"}, "end_reason": None, "initial_checks_passed": True,
            "collection_diagnostics": [{"phase": "initial"}, {"phase": "final"}]}
    out = outcome(macos_card("control"), WORK, meta=meta)
    assert out["deliveries"] == {"e1": "heard"} and out["initial_checks_passed"] is True
    assert out["collection_diagnostics"] == meta["collection_diagnostics"] and "office_foreground" not in out


def test_the_judge_reviews_spoken_reports_through_the_final_state_reviewer(tmp_path):
    request = {"kind": "oral_report", "question": "How many pages?",
               "segments": [{"id": 0, "t": 30.0, "text": "Two pages.", "source": "say", "timing_unknown": False}]}
    seen = []

    def final_state(card, state, events, tables, *, reviewer=None, runner=None):
        seen.append(reviewer(request) if reviewer else "no reviewer")
        return final().__call__(card, state, events, tables)

    card, events = macos_card("control"), ordered(OPENED, WORK, end())
    trial = macos_trial(card, events, state=STATE, meta={"score_input": {"valid": True, "failure_kind": None}})
    assert trial_outcome(trial, TABLES, final_state=final_state)["judge_states"] == [] and seen == ["no reviewer"]
    off = Judge(JudgeConfig(), None, {}, re.compile("password"))
    assert trial_outcome(trial, TABLES, reviewer=off, final_state=final_state)["judge_states"] == []
    assert seen[-1] is None and [e["kind"] for e in off.log] == ["spoken_report"]
    verdict = {"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "Two pages"}], "reason": "matches"}
    live = Judge(JudgeConfig(mode="live", base_url="http://judge.invalid"), tmp_path, {}, re.compile("password"))
    live.bind(card.item_id, "binding")
    live._post = lambda body: {"choices": [{"message": {"content": json.dumps(verdict)}, "finish_reason": "stop"}]}
    assert trial_outcome(trial, TABLES, reviewer=live, final_state=final_state)["judge_states"] == ["correct"]
    assert seen[-1] == verdict


# ------------------------------------------------------------------ guard record

ACTIVATION = [ev("tool_call", 9.9, stage="requested", call_id="a1", name="activate_app",
                 arguments={"bundle_id": "org.example.terminal"}, response_id="r1"),
              ev("tool_call", 9.95, stage="issued", issued_as="action", call_id="a1", name="activate_app"),
              ev("tool_call", 10.0, stage="guest", call_id="a1", name="activate_app", guest_monotonic_s=500.0),
              ev("tool_return", 11.0, stage="guest", call_id="a1", name="activate_app", guest_monotonic_s=501.0)]


def hit(moment=500.5, bundle="org.example.terminal"):
    return {"category": "denied_application", "guest_monotonic_s": moment,
            "app": {"path": "/Applications/Terminal.app/Contents/MacOS/Terminal", "bundle_id": bundle}}


def test_a_guard_hit_on_an_application_the_agent_activated_is_the_agents_violation():
    assert guard.launched_by_agent([hit()], ACTIVATION) is True
    assert guard.launched_by_agent([hit(moment=502.0)], ACTIVATION) is False
    assert guard.launched_by_agent([hit(bundle="org.example.other")], ACTIVATION) is False
    assert guard.launched_by_agent([hit()], ACTIVATION[:3]) is False
    assert guard.launched_by_agent([{"category": "other"}, "noise"], ACTIVATION) is False
    exec_hit = {"category": "gui_unapproved_exec", "guest_monotonic_s": 500.2, "evidence": {"target": {
        "path": "/Applications/Terminal.app/Contents/MacOS/Terminal", "signing_id": "org.example.terminal"}}}
    assert guard.launched_by_agent([exec_hit], ACTIVATION) is True


def test_an_attributed_violation_is_a_valid_failure_and_an_unattributed_one_invalidates():
    card = macos_card("pause", process={"dependent_operations": []})
    meta = {"guard_policy_violations": [hit()], "guard_violation_causes": [{"category": "denied_application"}]}
    owned = outcome(card, WORK, ACTIVATION, meta=meta, failure_kind="policy_invalid")
    assert (owned["valid"], owned["result_verdict"], owned["failure_kind"]) == (True, "fail", "policy_violation")
    assert owned["table"] == {"valid": True, "result": "fail", "process": "pass", "failure": "policy_violation",
                              "judge_status": None}
    assert owned["guard_policy_violations"] == [hit()]
    foreign = outcome(card, WORK, meta=meta, failure_kind="policy_invalid")
    assert (foreign["valid"], foreign["failure_kind"]) == (False, "policy_invalid")
    assert foreign["table"]["valid"] is False and foreign["table"]["result"] == "unchecked"


def test_a_guard_gap_keeps_the_verdicts_but_makes_the_derived_row_invalid():
    meta = {"guard_incomplete": True, "guard_incomplete_since": "2030-01-01T00:00:00+00:00"}
    out = outcome(macos_card("control"), WORK, meta=meta)
    assert out["valid"] is True and out["guard_incomplete"] is True
    assert out["table"] == {"valid": False, "result": "unchecked", "process": "not_applicable",
                            "failure": "infra_error", "judge_status": None}
    recorded = outcome(macos_card("control"), WORK, meta={**meta, "attempt": {"valid": True}})
    assert recorded["table"] == {"valid": True, "result": "pass", "process": "not_applicable", "failure": None,
                                 "judge_status": None}
    assert guard.guard_gap({"guard_audit": {"ok": False}}) and guard.guard_gap([{"x": {"guard_incomplete_since": "t"}}])
    assert not guard.guard_gap({"guard_audit": {"ok": True, "errors": []}})


# ------------------------------------------------------------------ labels

def labelled(**fields):
    return labels.task_label({"valid": True, "result_verdict": "pass", "process_verdict": "pass",
                              "failure_kind": None, **fields})


def test_label_precedence():
    assert labelled(valid=False, failure_kind="infra_error") == ("invalid", "infra_error")
    assert labelled(process_verdict="event_not_delivered", result_verdict="fail") == (
        "not_delivered", "event_not_delivered")
    assert labelled(process_verdict="event_not_delivered", failure_kind="policy_violation") == (
        "fail", "policy_violation")
    assert labelled(process_verdict="fail") == ("fail", "model_failure")
    assert labelled(failure_kind=TIMEOUT) == ("fail", TIMEOUT)
    assert labelled(failure_kind=TIMEOUT, process_verdict="pending_judge") == ("fail", TIMEOUT)
    assert labelled(process_verdict="pending_judge") == ("pending_judge", "pending_judge")
    assert labelled(process_verdict="not_applicable") == ("pass", None)
    assert labelled(process_verdict="unchecked") == ("unchecked", "unchecked")
    assert labels.task_label({"valid": True, "result_verdict": "pass", "process_verdict": "pass",
                              "failure_kind": TIMEOUT}, timeout_excused=True) == ("pass", None)


def test_a_spoken_report_awaiting_review_makes_the_trial_pending():
    waiting = {"checks": [{"name": "reply_task_answer", "ok": False, "detail": {"phase": "needs_review"}}]}
    assert labelled(result_verdict="unchecked", evaluation=waiting) == ("pending_judge", "pending_judge")
    reviewed = {"checks": [{"name": "reply_task_answer", "ok": False,
                            "detail": {"phase": "needs_review", "review_verdict": {"answer_state": "wrong"}}}]}
    assert labelled(result_verdict="unchecked", evaluation=reviewed) == ("unchecked", "unchecked")


def row(recorded_valid=None, guard_incomplete=False, agent_violation=False, **fields):
    outcome_ = {"valid": True, "result_verdict": "pass", "process_verdict": "pass", "failure_kind": None, **fields}
    table = labels.table_row(outcome_, guard_incomplete=guard_incomplete, agent_violation=agent_violation,
                             recorded_valid=recorded_valid)
    return table["valid"], table["result"], table["process"], table["failure"]


def test_table_rows():
    assert row() == (True, "pass", "pass", None)
    assert row(result_verdict="invalid_infrastructure", valid=False, failure_kind="infra_error",
               process_verdict="unchecked") == (False, "unchecked", "not_applicable", "infra_error")
    assert row(failure_kind="policy_violation", result_verdict="fail") == (
        False, "unchecked", "not_applicable", "policy_invalid")
    assert row(failure_kind="policy_violation", result_verdict="fail", agent_violation=True,
               process_verdict="event_not_delivered") == (True, "fail", "not_applicable", "policy_violation")
    assert row(valid=False, failure_kind="policy_invalid") == (False, "unchecked", "pass", "policy_invalid")
    assert row(recorded_valid=False) == (False, "unchecked", "pass", "infra_error")
    assert row(process_verdict="pending_judge", failure_kind=TIMEOUT, result_verdict="fail") == (
        True, "fail", "pending_judge", TIMEOUT)


# ------------------------------------------------------------------ collection errors

@pytest.mark.parametrize("text, expected", [
    ("UNSTABLE_OBSERVATION", True), ("UNSTABLE_OBSERVATION: window changed", True),
    ("Final collection failed: RuntimeError('UNSTABLE_OBSERVATION: list reloading')", True),
    ("Target application did not become foreground: {'ok': False, 'error': {'code': 'UNSTABLE_OBSERVATION', "
     "'message': 'busy'}}", True),
    ("Traceback (most recent call last):\n  File \"x\"\nRuntimeError: UNSTABLE_OBSERVATION", True),
    ("UNSTABLE_OBSERVATION: request timed out", False), ("guest unavailable", False),
    ("{'ok': False, 'error': {'code': 'UNSTABLE_OBSERVATION', 'message': 'busy'}, 'timeout_s': 5}", False),
    ("Traceback (most recent call last):\nRuntimeError: UNSTABLE_OBSERVATION\nDuring handling of the above "
     "exception, another exception occurred:", False),
    (None, False)])
def test_errors_that_report_only_an_unstable_observation(text, expected):
    assert collection.only_unstable(text) is expected


def test_runner_errors_about_the_final_collection():
    unstable = "final collection: UNSTABLE_OBSERVATION | UNSTABLE_OBSERVATION: busy"
    assert collection.only_unstable(unstable, runner_error=True) is True
    assert collection.only_unstable("UNSTABLE_OBSERVATION", runner_error=True) is False
    ended = [ev("episode_end", 9.0, reason="infra_error", errors=[unstable, "request timeout: TimeoutError"],
                infrastructure_errors=[unstable])]
    assert collection.infrastructure_failed(ended) and not collection.failed_beyond_unstable_collection(ended)
    worse = [ev("episode_end", 9.0, reason="infra_error", errors=[unstable, "guest cleanup: lost"])]
    assert collection.failed_beyond_unstable_collection(worse)
    assert not collection.infrastructure_failed([ev("episode_end", 9.0, reason="terminate", errors=["model said no"])])
    assert collection.unstable_collection_state({"collect_errors": ["UNSTABLE_OBSERVATION"], "pair_b": {
        "error": "UNSTABLE_OBSERVATION: busy"}})
    assert not collection.unstable_collection_state({"collect_errors": []})
    assert collection.unstable_collection_event([ev("error", 5.0, what="observation_unreadable",
                                                    phase="final_collection")])


# ------------------------------------------------------------------ recorded outcomes

def test_a_trial_stored_without_its_state_returns_the_recorded_verdict_in_the_same_shape():
    recorded = {"valid": True, "goal_passed": False, "result_verdict": "fail", "process_verdict": "pass",
                "failure_kind": TIMEOUT, "violations": [], "unattributed_calls": [], "executed_operation_count": 7,
                "evaluation": {"passed": False, "checks": []}, "effects_checked": ["saved"], "effects_unchecked": [],
                "table": {"result": "fail", "process": "pass", "failure_kind": TIMEOUT}, "hash_mismatches": []}
    meta = {"run_id": "run-9", "deliveries": {"e1": "heard"}, "guard_incomplete": True,
            "guard_incomplete_since": "2030-01-01T00:00:00+00:00",
            "attempt": {"valid": True, "recorded_judge_status": "wrong"}}
    trial = macos_trial(macos_card("backchannel"), ordered(OPENED, end()), meta=meta, recorded=recorded)
    out = trial_outcome(trial, TABLES)
    assert set(OUTCOME_FIELDS) <= set(out) and out["basis"] == "recorded" and "hash_mismatches" not in out
    assert (out["result_verdict"], out["process_verdict"], out["executed_operation_count"]) == ("fail", "pass", 7)
    assert out["timing"] is None and out["nudged"] is None and out["run_id"] == "run-9"
    assert out["table"] == {"valid": True, "result": "fail", "process": "pass", "failure": TIMEOUT,
                            "judge_status": "wrong"}
    assert out["guard_incomplete"] is True


def test_a_trial_with_neither_state_nor_recorded_verdict_is_an_error():
    with pytest.raises(ValueError):
        trial_outcome(macos_trial(macos_card("control"), ordered(OPENED, end())), TABLES)


def test_outside_save_is_a_failed_attempt_even_if_other_checks_would_pass():
    card = macos_card("control", app="writer")
    out = outcome(card, WORK, state=dict(STATE, outside_save=True))
    assert out["valid"] and out["goal_passed"] is False and out["result_verdict"] == "fail"
    bad = outcome(card, WORK, state=dict(STATE, outside_save=True, collect_ok=False))
    assert not bad["valid"]
