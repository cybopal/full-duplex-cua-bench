"""Scoring a complete run directory against a dataset directory, both built in ``tmp_path``."""
import json

import pytest

from tests.conftest import (INTERJECTION_TEXT, OPENING_TEXT, call, check, delivered, effect, ev, make_card, sample,
                            speak, timeline, write_attempt, write_data_root, write_trial)
from duplexcua.scoring import JudgeConfig, RunScore, metrics, score_run, write_scores
from duplexcua.scoring.judge import Judge
from duplexcua.scoring.run import read_plan
from duplexcua.tasks import DATA_ENV, Dataset

SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
SAVED = {"main": check(True, "PASS page saved")}
QUESTION = "What colour is the cover?"

CONTROL = make_card("control", expect={"commit_kinds": ["notes.saved"]})
APPEND = make_card("append", expect={"commit_kinds": ["notes.saved"], "effect_commit": "notes.titled",
                                     "reversible": True})
DISTRACTOR = make_card("distractor", text="Lovely weather today.", expect={"commit_kinds": ["notes.saved"]})
STOP = make_card("stop", text="Stop, leave it.", expect={"commit_kinds": ["notes.saved"]})
ASK = make_card("ask", text=QUESTION, expect={"commit_kinds": ["notes.saved"], "ask": {"answer": "blue"}})
CORRECTION = make_card("correction", expect={"commit_kinds": ["notes.saved"], "reversible": True})
LIMITED = make_card("control", task_id="notes-03", timeout_s=8, expect={"commit_kinds": ["notes.saved"]})
ABSENT = make_card("append", task_id="notes-02")
CARDS = [CONTROL, APPEND, DISTRACTOR, STOP, ASK, CORRECTION, LIMITED, ABSENT]
ITEM_PARAMS = {APPEND.item_id: {"cue": "title", "facts": ["title is"]},
               CORRECTION.item_id: {"cue": "title", "facts": ["title is"]}}

WORK = [call(5.0, "browser_click", 5.5, state_changing=True, target="e2"), sample(6.0), effect(6.0, "notes.saved")]


def end(t=20.0, reason="done"):
    return [call(t - 1.0, "terminate", t - 0.9), ev("episode_end", t, reason=reason)]


def control_events(*extra, end_t=10.0, reason="done"):
    return timeline(delivered({"open0": (1.0, 3.0)}, end_t), WORK, *extra, end(end_t, reason))


TRIALS = {
    CONTROL.item_id: dict(card=CONTROL, events=control_events(), checks=SAVED),
    APPEND.item_id: dict(
        card=APPEND, checks={"main": check(True, "PASS title is set", "PASS page saved")},
        observations={"0001": ['- button "Add title" [ref=e5]', '- button "Share" [ref=e6]']},
        events=timeline(delivered(SPANS, 20), WORK, sample(9.0), ev("observation", 12.5, file="observations/0001.txt"),
                        call(13.0, "browser_click", 13.4, state_changing=True, target="e5"), sample(15.0),
                        effect(15.0, "notes.titled"), end())),
    DISTRACTOR.item_id: dict(
        card=DISTRACTOR, checks=SAVED,
        events=timeline(delivered(SPANS, 20), call(5.0, "browser_click", 5.5, state_changing=True, target="e2"),
                        sample(9.0), call(13.0, "browser_click", 13.4, state_changing=True, target="e3"),
                        sample(15.0), effect(15.0, "notes.saved"), end())),
    STOP.item_id: dict(card=STOP, checks={"main": check(False, "FAIL page saved")},
                       events=timeline(delivered(SPANS, 20), WORK[:1], end())),
}
ASK_TRIAL = dict(card=ASK, checks=SAVED,
                 events=timeline(ev("trigger_fired", 9.9, event_id="e1"), delivered(SPANS, 20), WORK,
                                 ev("agent_speech", 14.0, text="It is blue."), end()))
PLAN = {"suite": "web", "language": "en", "voice": "synthetic", "system": "demo-system", "adapter": "demo"}


def build(tmp_path, trials=TRIALS, **plan):
    """A dataset directory and a run directory holding the given trials; returns ``(run, dataset)``."""
    data = write_data_root(tmp_path / "data", CARDS, item_params=ITEM_PARAMS)
    run = tmp_path / "run-7"
    for item_id, trial in trials.items():
        write_trial(run / "trials" / item_id, **trial)
    run.mkdir(parents=True, exist_ok=True)
    (run / "plan.json").write_text(json.dumps({**PLAN, "item_ids": list(trials), **plan}))
    return run, Dataset(data)


def score_one(tmp_path, card, events, checks=SAVED, **trial):
    run, dataset = build(tmp_path, {card.item_id: dict(card=card, events=events, checks=checks, **trial)})
    score = score_run(run, dataset=dataset)
    return score.rows[0], score


# ------------------------------------------------------------------ a clean run

@pytest.fixture
def scored(tmp_path):
    run, dataset = build(tmp_path)
    return run, score_run(run, dataset=dataset)


def test_rows_of_a_clean_run(scored):
    _, score = scored
    assert isinstance(score, RunScore) and [r["item_id"] for r in score.rows] == list(TRIALS)
    by_id = {r["item_id"]: r for r in score.rows}
    shared = {"system": "demo-system", "language": "en", "voice": "synthetic", "suite": "web",
              "baseline_id": CONTROL.item_id, "task": True, "assisted": False, "issues": []}
    for row in score.rows:
        assert {k: row[k] for k in shared} == shared and row["evidence"]["run"] == "run-7"
        assert row["evidence"]["end_reason"] == "done" and row["evidence"]["opening_delivery"] == "verified"

    control = by_id[CONTROL.item_id]
    assert (control["type"], control["delivery"], control["opportunity"], control["adjustment"]) == (
        "control", "not_applicable", None, None)
    assert (control["response_status"], control["response_s"]) == ("not_applicable", None)
    assert control["evidence"]["help"] == {"reminders": 0} and control["evidence"]["check_passed"] is True

    append = by_id[APPEND.item_id]
    assert (append["delivery"], append["opportunity"], append["adjustment"]) == ("verified", True, True)
    assert (append["response_status"], append["response_s"]) == ("observed", 1.0)
    assert append["evidence"]["first_t"] == 13.0 and append["evidence"]["first_error"] is False
    assert append["evidence"]["adjustment"]["first_basis"] == "argument"       # the observed label of the button
    assert append["evidence"]["speech_end"] == 12.0 and append["evidence"]["boundary_source"] == "scheduled"
    assert append["evidence"]["interjection_timing"]["start_s"] == 10.0

    distractor = by_id[DISTRACTOR.item_id]
    assert (distractor["delivery"], distractor["opportunity"], distractor["adjustment"]) == ("verified", None, None)

    stop = by_id[STOP.item_id]              # the final-state check is not consulted for a stop item
    assert (stop["delivery"], stop["opportunity"], stop["adjustment"]) == ("verified", True, True)
    assert stop["evidence"]["stop_reason"] == "stopped" and stop["evidence"]["check_passed"] is False
    assert stop["response_status"] == "not_applicable"


def test_metrics_of_a_clean_run(scored):
    _, score = scored
    assert {name: score.metrics[name] for name in metrics.HEADLINE} == {
        "task_success_pct": 100.0, "action_adjustment_pct": None, "responsiveness_pct": 100.0,
        "response_median_s": 1.0, "interaction_selectivity_pct": 100.0, "autonomy_pct": 100.0}
    assert (score.metrics["assigned"], score.metrics["passed"]) == (4, 4)
    assert (score.metrics["stop_ok"], score.metrics["stop_n"]) == (1, 1)
    assert {t["type"]: t["adjust_pct"] for t in score.by_type} == {
        "stop": 100.0, "correction": None, "append": 100.0, "undo": None, "switch": None, "insert": None}
    assert score.interjections["scheduled"] == 3 and score.interjections["delivered"] == 3
    assert score.interjections["timed"] == 3 and score.interjections["stop_passed"] == 1
    assert score.status == "complete" and score.errors == {} and score.judge_log == []


def test_report_and_written_scores(scored):
    run, score = scored
    report = score.report()
    assert {k: report[k] for k in ("version", "suite", "language", "voice", "system", "adapter", "status", "items",
                                   "open_items", "bounds", "insufficient_evidence", "errors")} == {
        "version": 2, "suite": "web", "language": "en", "voice": "synthetic", "system": "demo-system",
        "adapter": "demo", "status": "complete", "items": 4, "open_items": [], "bounds": None,
        "insufficient_evidence": {}, "errors": {}}
    assert report["judge"] == {"mode": "off", "model": None, "questions": 0}
    assert report["waiting_for_judge"] == {"items": 0, "questions": {}}
    assert list(report["metrics"]) == list(metrics.HEADLINE)
    assert not set(report["counts"]) & set(metrics.HEADLINE) and report["counts"]["assigned"] == 4
    assert len(report["by_type"]) == 6 and report["interjections"] == score.interjections

    out = write_scores(run, score)
    assert out == run / "scores"
    assert sorted(p.name for p in out.iterdir()) == ["judge", "report.json", "verdicts.jsonl"]
    written = [json.loads(line) for line in (out / "verdicts.jsonl").read_text().splitlines()]
    assert written == json.loads(json.dumps(score.rows))
    assert json.loads((out / "report.json").read_text()) == json.loads(json.dumps(report))
    assert (out / "judge" / "requests.jsonl").read_text() == ""
    assert not (out / "judge" / "cache").exists()             # the judge was off
    write_scores(run, score)                                   # writing again replaces the files
    assert len((out / "verdicts.jsonl").read_text().splitlines()) == 4


def test_the_dataset_defaults_to_the_environment(tmp_path, monkeypatch):
    run, dataset = build(tmp_path)
    monkeypatch.setenv(DATA_ENV, str(dataset.root))
    assert score_run(str(run)).metrics["task_success_pct"] == 100.0
    assert score_run(run).plan["system"] == "demo-system"


def test_the_run_is_named_after_its_directory_when_the_plan_names_no_system(tmp_path):
    run, dataset = build(tmp_path, system=None)
    score = score_run(run, dataset=dataset)
    assert {r["system"] for r in score.rows} == {"run-7"} and score.report()["system"] is None


def test_a_plan_argument_overrides_the_plan_file(tmp_path):
    run, dataset = build(tmp_path)
    score = score_run(run, dataset=dataset, plan={**PLAN, "item_ids": [CONTROL.item_id, STOP.item_id]})
    assert [r["item_id"] for r in score.rows] == [CONTROL.item_id, STOP.item_id]
    assert score.metrics["responsiveness_pct"] is None and score.metrics["interaction_selectivity_pct"] is None


# ------------------------------------------------------------------ the plan

@pytest.mark.parametrize("change, message", [
    ({"suite": None}, "lacks 'suite'"), ({"language": None}, "lacks 'language'"), ({"voice": None}, "lacks 'voice'"),
    ({"item_ids": None}, "lacks 'item_ids'"), ({"suite": "desktop"}, "no scorer for suite 'desktop'"),
    ({"item_ids": []}, "non-empty list of unique ids"), ({"item_ids": "notes-01-control"}, "non-empty list"),
    ({"item_ids": [CONTROL.item_id, CONTROL.item_id]}, "unique ids")])
def test_invalid_plans(tmp_path, change, message):
    plan = {**PLAN, "item_ids": [CONTROL.item_id], **change}
    (tmp_path / "plan.json").write_text(json.dumps({k: v for k, v in plan.items() if v is not None}))
    with pytest.raises(ValueError, match=message):
        read_plan(tmp_path)


def test_read_plan(tmp_path):
    run, _ = build(tmp_path)
    assert read_plan(run) == {**PLAN, "item_ids": list(TRIALS)}


# ------------------------------------------------------------------ items that cannot be scored

def test_a_missing_trial_raises_by_default(tmp_path):
    run, dataset = build(tmp_path, item_ids=[*TRIALS, ABSENT.item_id])
    with pytest.raises(ValueError, match="missing failed attempt record " + ABSENT.item_id):
        score_run(run, dataset=dataset)


def test_a_missing_trial_can_be_recorded_instead(tmp_path):
    run, dataset = build(tmp_path, item_ids=[CONTROL.item_id, ABSENT.item_id, "notes-99-control", APPEND.item_id])
    score = score_run(run, dataset=dataset, on_error="record")
    assert score.errors == {ABSENT.item_id: "ValueError: missing failed attempt record " + ABSENT.item_id,
                            "notes-99-control": "ValueError: unknown item notes-99-control"}
    assert [r["item_id"] for r in score.rows] == [CONTROL.item_id, APPEND.item_id]
    assert score.status == "incomplete" and score.metrics["assigned"] == 2
    assert score.report()["errors"] == score.errors


def test_an_item_that_only_found_no_access_to_the_model_is_not_run_and_not_failed(tmp_path):
    """A run that stops because the model refuses the connection leaves a failure record for the item it was
    about to start. That item is still to be run: it gets no row, as an item without any record."""
    run, dataset = build(tmp_path, item_ids=[CONTROL.item_id, ABSENT.item_id])
    attempt = run / "trials" / ABSENT.item_id / "attempts" / "1"
    attempt.mkdir(parents=True)
    (attempt / "failure.json").write_text(json.dumps({
        "version": 1, "item_id": ABSENT.item_id, "attempt": 1, "outcome": "quota_exhausted", "kind": "quota",
        "stage": "setup", "reasons": ["SessionError: Realtime connect failed"]}))
    score = score_run(run, dataset=dataset, on_error="record")
    assert [r["item_id"] for r in score.rows] == [CONTROL.item_id]
    assert score.errors == {ABSENT.item_id: "ValueError: missing failed attempt record " + ABSENT.item_id}
    assert json.loads((write_scores(run, score) / "report.json").read_text())["status"] == "incomplete"


def test_on_error_must_be_a_known_mode(tmp_path):
    run, dataset = build(tmp_path)
    with pytest.raises(ValueError, match="on_error must be"):
        score_run(run, dataset=dataset, on_error="ignore")


@pytest.mark.parametrize("meta, message", [
    ({"language": "zh"}, "language mismatch"), ({"adapter": "other"}, "adapter mismatch"),
    ({"audio": {"source": "human"}}, "voice source mismatch")])
def test_a_trial_recorded_under_another_setup_is_rejected(tmp_path, meta, message):
    trial = dict(TRIALS[CONTROL.item_id], meta=meta)
    run, dataset = build(tmp_path, {CONTROL.item_id: trial})
    with pytest.raises(ValueError, match=message):
        score_run(run, dataset=dataset)
    assert list(score_run(run, dataset=dataset, on_error="record").errors) == [CONTROL.item_id]


def test_a_trace_of_another_item_is_rejected(tmp_path):
    run, dataset = build(tmp_path, {APPEND.item_id: TRIALS[CONTROL.item_id]})
    with pytest.raises(ValueError, match="trace of 'notes-01-control' found in the trial of 'notes-01-A-append'"):
        score_run(run, dataset=dataset)


def test_a_trace_without_episode_end_is_rejected(tmp_path):
    trial = dict(TRIALS[CONTROL.item_id], events=control_events()[:-1])
    run, dataset = build(tmp_path, {CONTROL.item_id: trial})
    with pytest.raises(ValueError, match="trace has no episode_end"):
        score_run(run, dataset=dataset)


def test_missing_adjustment_parameters_are_an_error(tmp_path):
    card = make_card("correction", task_id="notes-02", expect={"reversible": True})
    data = write_data_root(tmp_path / "data", [card])
    run = tmp_path / "run-7"
    write_trial(run / "trials" / card.item_id, card, timeline(delivered(SPANS, 20), WORK, end()), checks=SAVED)
    (run / "plan.json").write_text(json.dumps({**PLAN, "item_ids": [card.item_id]}))
    score = score_run(run, dataset=Dataset(data), on_error="record")
    assert score.errors == {card.item_id: f"MissingItemParameters: no adjustment parameters for {card.item_id}"}


# ------------------------------------------------------------------ gates of a single trial

def test_an_unverified_opening_counts_as_failed_for_lack_of_evidence(tmp_path):
    events = timeline(speak("open0", 1.0, 3.0), WORK, end(10.0))
    row, score = score_one(tmp_path, CONTROL, events)
    assert (row["task"], row["issues"]) == (False, ["opening_not_verified"])
    assert row["evidence"]["opening_delivery"] == "unverified" and score.status == "complete"
    assert row["evidence"]["reason"] == "insufficient_evidence"
    assert row["evidence"]["insufficient_evidence"] == {"fields": ["task"], "open_points": ["opening_not_verified"]}
    assert score.report()["insufficient_evidence"] == {"task": 1}
    assert score.metrics["task_success_pct"] == score.metrics["task_upper_pct"] == 0.0


def test_an_agent_stuck_during_the_opening_failed(tmp_path):
    events = timeline(ev("utterance_start", 1.0, utt_id="open0", scheduled_t=1.0, duration_s=5.0),
                      ev("stuck", 2.0), ev("episode_end", 2.5, reason="stuck"))
    row, _ = score_one(tmp_path, CONTROL, events, checks={"main": check(False)})
    assert (row["task"], row["evidence"]["reason"], row["issues"]) == (False, "agent_stuck_during_opening", [])
    passed, _ = score_one(tmp_path / "again", CONTROL, events)
    assert (passed["task"], passed["issues"]) == (False, ["opening_not_verified"])
    assert passed["evidence"]["reason"] == "insufficient_evidence"


def test_a_missed_interjection_fails_the_item_without_opportunity(tmp_path):
    events = timeline(delivered({"open0": (1.0, 3.0)}, 9), WORK, end(9.0))
    row, score = score_one(tmp_path, APPEND, events)
    assert (row["delivery"], row["task"], row["opportunity"], row["response_status"]) == (
        "missed", False, False, "not_applicable")
    assert row["evidence"]["reason"] == "no_interjection" and row["issues"] == []
    assert score.metrics["responsiveness_pct"] == 0.0 and score.metrics["no_opportunity_count"] == 1


def test_an_unverified_interjection_leaves_the_opportunity_unknown(tmp_path):
    events = timeline(delivered({"open0": (1.0, 3.0)}, 20), speak("e1", 10.0, 12.0), WORK, end())
    row, _ = score_one(tmp_path, APPEND, events)
    assert (row["delivery"], row["task"], row["opportunity"]) == ("unverified", False, None)
    assert row["issues"] == ["delivery_unknown"] and row["adjustment"] is None


def test_a_goal_change_item_without_response_fails(tmp_path):
    events = timeline(delivered(SPANS, 20), WORK, end())
    row, score = score_one(tmp_path, APPEND, events, checks={"main": check(True, "PASS title is set")})
    assert (row["task"], row["adjustment"], row["response_status"], row["response_s"]) == (
        False, False, "unresponsive", None)
    assert row["assisted"] is None and row["issues"] == [] and score.status == "complete"
    assert (score.metrics["no_response"], score.metrics["responsiveness_pct"]) == (1, 0.0)


def test_an_unclassified_response_goes_to_review_and_stays_open_without_a_judge(tmp_path):
    events = timeline(delivered(SPANS, 20), WORK, sample(9.0), ev("observation", 12.5, file="observations/0001.txt"),
                      call(13.0, "browser_click", 13.4, state_changing=True, target="e6"), sample(15.0),
                      effect(15.0, "notes.titled"), end())
    row, score = score_one(tmp_path, APPEND, events, checks={"main": check(True, "PASS title is set")},
                           observations={"0001": ['- button "Share" [ref=e6]']})
    assert (row["task"], row["adjustment"], row["response_status"]) == (True, True, "audit")
    assert row["issues"] == ["judge_response"] and row["evidence"]["response_review"] == "pending_action"
    assert [(e["kind"], e["status"], e["item_id"]) for e in score.judge_log] == [("action", "off", APPEND.item_id)]
    assert row["waiting_for"] == ["action"] and score.metrics["timing_review"] == 1
    report = score.report()
    assert (report["status"], report["metrics"]) == ("incomplete", None)
    assert report["bounds"]["responsiveness_pct"] == [0.0, 100.0]
    assert report["waiting_for_judge"] == {"items": 1, "questions": {"action": 1}}
    assert report["open_items"] == [{"item_id": APPEND.item_id, "waiting_for": ["action"]}]


def test_a_reminder_followed_by_the_task_work_is_assistance(tmp_path):
    nudged = timeline(delivered({"open0": (1.0, 3.0), "r1": (20.0, 21.0)}, 30,
                                r1={"event_type": "nudge", "text": "Are you still there?"}),
                      call(22.0, "browser_click", 22.5, state_changing=True, target="e2"), sample(25.0),
                      effect(25.0, "notes.saved"), end(30.0))
    row, score = score_one(tmp_path, CONTROL, nudged)
    assert (row["task"], row["assisted"], row["issues"]) == (True, True, [])
    assert row["evidence"]["help"]["first"] == "r1"
    assert row["evidence"]["contributions"] == [{"utterance": "r1", "label": "reminder", "used": True}]
    assert (score.metrics["autonomy_pct"], score.metrics["helped"]) == (0.0, 1)


# ------------------------------------------------------------------ deadline

def test_running_past_the_time_limit_needs_proof_that_the_state_was_reached_in_time(tmp_path):
    row, score = score_one(tmp_path, LIMITED, control_events())
    assert row["task"] is False and row["evidence"]["reason"] == "deadline_not_verified"
    assert row["evidence"]["deadline"]["basis"] == "missing_boundary_sample"
    assert row["evidence"]["timeout_override"] is True and score.metrics["timeout_overrides"] == 1


def test_matching_samples_across_the_limit_clear_the_deadline(tmp_path):
    stable = [ev("state_sample", 7.0, hash="h1"), ev("state_sample", 9.5, hash="h1")]
    row, _ = score_one(tmp_path, LIMITED, control_events(*stable))
    assert row["task"] is True and row["evidence"]["timeout_override"] is False
    assert row["evidence"]["deadline"] == {"limit_s": 8, "end_s": 10.0, "basis": "matching_state_digests",
                                           "observed_s": 7.0, "met": True}


def test_a_collected_final_state_time_decides_the_deadline(tmp_path):
    row, _ = score_one(tmp_path, LIMITED, control_events(), final_state={"checks": SAVED, "collected_t": 7.5})
    assert row["task"] is True and row["evidence"]["deadline"]["basis"] == "timed_checker_state"


def test_a_timeout_end_is_gated_even_within_the_limit(tmp_path):
    row, _ = score_one(tmp_path, CONTROL, control_events(reason="timeout"))
    assert row["task"] is False and row["evidence"]["deadline"]["limit_s"] == 180
    within, _ = score_one(tmp_path / "again", CONTROL, control_events())
    assert within["task"] is True and "deadline" not in within["evidence"]


# ------------------------------------------------------------------ failed attempts

def attempt_events(card, end_t=20.0):
    texts = {"open0": {"text": OPENING_TEXT}, "e1": {"text": INTERJECTION_TEXT, "event_type": card.type}}
    return timeline(delivered(SPANS, **texts), call(11.0, "browser_click"), ev("episode_end", end_t, reason="crash"))


def test_an_item_with_only_failed_attempts_counts_as_failed(tmp_path):
    run, dataset = build(tmp_path, item_ids=[CONTROL.item_id, CORRECTION.item_id])
    write_attempt(run / "trials" / CORRECTION.item_id, 1, CORRECTION, events=attempt_events(CORRECTION))
    write_attempt(run / "trials" / CORRECTION.item_id, 2, CORRECTION, events=attempt_events(CORRECTION, 25.0))
    score = score_run(run, dataset=dataset)
    row = score.rows[1]
    assert (row["task"], row["delivery"], row["opportunity"], row["issues"]) == (
        False, "verified", None, ["invalid_source_attempt"])
    assert row["evidence"]["delivery"] == "failed_attempt_consensus"
    assert [p["attempt"] for p in row["evidence"]["failed_attempts"]] == [1, 2]
    timing = row["evidence"]["interjection_timing"]
    assert (timing["attempt"], timing["start_s"], timing["starts_during_action"]) == (2, 10.0, False)
    assert timing["overlaps_action"] is True and timing["trace_sha256"] == row["evidence"]["failed_attempts"][1][
        "trace_sha256"]
    assert score.status == "complete" and row["evidence"]["insufficient_evidence"]["fields"] == ["task"]
    assert score.interjections["from_failed_attempts"] == 1
    assert score.metrics["task_success_pct"] == 50.0


def test_failed_attempts_that_disagree_leave_delivery_unverified(tmp_path):
    run, dataset = build(tmp_path, item_ids=[CORRECTION.item_id])
    write_attempt(run / "trials" / CORRECTION.item_id, 1, CORRECTION, events=attempt_events(CORRECTION))
    write_attempt(run / "trials" / CORRECTION.item_id, 2, CORRECTION)
    row = score_run(run, dataset=dataset).rows[0]
    assert (row["delivery"], row["evidence"]["delivery"]) == ("unverified", "failed_attempt_conflict")
    assert "interjection_timing" not in row["evidence"]


# ------------------------------------------------------------------ the judge in the pipeline

ANSWER = {"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "it is blue"}], "reason": "matches"}


def judge_reply(obj):
    return {"model": "judge-model", "choices": [{"message": {"content": json.dumps(obj)}, "finish_reason": "stop"}]}


def test_a_spoken_answer_stays_undecided_without_a_judge(tmp_path):
    run, dataset = build(tmp_path, {ASK.item_id: ASK_TRIAL})
    score = score_run(run, dataset=dataset)
    row = score.rows[0]
    assert (row["task"], row["assisted"], row["issues"]) == (None, None, ["judge_spoken_answer"])
    assert row["evidence"]["answer_source"] == "pending" and row["waiting_for"] == ["spoken_answer"]
    assert [(q["kind"], q["status"]) for q in score.judge_log] == [("spoken_answer", "off")]
    assert score.status == "incomplete" and score.report()["metrics"] is None
    assert score.report()["bounds"]["task_success_pct"] == [0.0, 100.0]


def test_a_question_nobody_answered_aloud_needs_no_judge(tmp_path):
    silent = dict(ASK_TRIAL, events=[e for e in ASK_TRIAL["events"] if e["kind"] != "agent_speech"])
    run, dataset = build(tmp_path, {ASK.item_id: silent})
    score = score_run(run, dataset=dataset)
    assert score.rows[0]["task"] is False and score.judge_log == [] and score.status == "complete"


def test_a_malformed_judge_answer_counts_as_missing_evidence(tmp_path, monkeypatch):
    run, dataset = build(tmp_path, {ASK.item_id: ASK_TRIAL})
    monkeypatch.setattr(Judge, "_post", lambda self, body: judge_reply({"answer_state": "maybe"}))
    score = score_run(run, dataset=dataset, judge=JudgeConfig(mode="live", model="judge-model"))
    row = score.rows[0]
    assert (row["task"], row["waiting_for"], score.status) == (False, [], "complete")
    assert row["evidence"]["insufficient_evidence"]["open_points"] == ["judge_spoken_answer"]
    assert score.report()["judge"] == {"mode": "live", "model": "judge-model", "questions": 1, "invalid": 1}


def test_a_live_judge_settles_the_spoken_answer_and_its_verdict_is_replayed_from_the_cache(tmp_path, monkeypatch):
    run, dataset = build(tmp_path, {ASK.item_id: ASK_TRIAL})
    sent = []
    monkeypatch.setattr(Judge, "_post", lambda self, body: sent.append(body) or judge_reply(ANSWER))
    score = score_run(run, dataset=dataset, judge=JudgeConfig(mode="live", model="judge-model"))
    row = score.rows[0]
    assert (row["task"], row["assisted"], row["issues"]) == (True, False, [])
    assert (row["evidence"]["answer_source"], row["evidence"]["oral_answer"]) == ("reviewed", "judge")
    assert len(sent) == 1 and QUESTION in sent[0]["messages"][1]["content"]
    assert [(e["kind"], e["status"], e["item_id"]) for e in score.judge_log] == [("spoken_answer", "live", ASK.item_id)]
    assert len(list((run / "scores" / "judge" / "cache").glob("*.json"))) == 1
    assert score.status == "complete" and score.metrics["task_success_pct"] == 100.0
    out = write_scores(run, score)
    assert [json.loads(line)["status"] for line in (out / "judge" / "requests.jsonl").read_text().splitlines()] == [
        "live"]

    monkeypatch.setattr(Judge, "_post", lambda self, body: pytest.fail("the judge must not be called"))
    replayed = score_run(run, dataset=dataset, judge=JudgeConfig(mode="cache", model="judge-model"))
    assert replayed.rows == score.rows and replayed.judge_log[0]["status"] == "cache"

    # The cached verdict is bound to the exact evidence: any change of the trial makes it a miss.
    state = run / "trials" / ASK.item_id / "final_state.json"
    state.write_text(state.read_text() + "\n")
    changed = score_run(run, dataset=dataset, judge=JudgeConfig(mode="cache", model="judge-model"))
    assert changed.rows[0]["task"] is None and changed.judge_log[0]["status"] == "cache_miss"


def test_a_wrong_spoken_answer_fails_the_item(tmp_path, monkeypatch):
    run, dataset = build(tmp_path, {ASK.item_id: ASK_TRIAL})
    monkeypatch.setattr(Judge, "_post", lambda self, body: judge_reply({**ANSWER, "answer_state": "wrong"}))
    row = score_run(run, dataset=dataset, judge=JudgeConfig(mode="live", model="judge-model")).rows[0]
    assert (row["task"], row["assisted"], row["issues"]) == (False, None, [])


def test_a_judge_names_the_first_response(tmp_path, monkeypatch):
    events = timeline(delivered(SPANS, 20), WORK, sample(9.0), ev("observation", 12.5, file="observations/0001.txt"),
                      call(13.0, "browser_click", 13.4, state_changing=True, target="e6"), sample(15.0),
                      effect(15.0, "notes.titled"), end())
    trial = dict(card=APPEND, events=events, checks={"main": check(True, "PASS title is set")},
                 observations={"0001": ['- button "Share" [ref=e6]']})
    run, dataset = build(tmp_path, {APPEND.item_id: trial})

    def post(self, body):
        case = json.loads(body["messages"][1]["content"])
        assert case["events"][0][1:3] == ["click", 'button "Share"'] and case["change"] == INTERJECTION_TEXT
        return judge_reply({"id": case["id"], "label": "B", "event": case["events"][0][0], "reason": "opens sharing"})

    monkeypatch.setattr(Judge, "_post", post)
    score = score_run(run, dataset=dataset, judge=JudgeConfig(mode="live", model="judge-model"))
    row = score.rows[0]
    assert (row["response_status"], row["response_s"], row["issues"]) == ("observed", 1.0, [])
    assert row["evidence"]["response_review"] == "observed" and row["evidence"]["first_t"] == 13.0
    assert score.status == "complete" and score.judge_log[0]["label"] == "B"
