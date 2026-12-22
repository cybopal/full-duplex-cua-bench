"""The final-state verdict end to end, with synthetic check functions, tables and cards."""

import pytest

from duplexcua.api import ItemCard
from duplexcua.scoring.checks.registry import RegistryRunner, check, register
from duplexcua.scoring.final_state import FinalStateTables, final_state_verdict
from duplexcua.scoring.final_state.evaluation import select_checks
from duplexcua.scoring.final_state.predicate_rules import RULES, apply_rules
from duplexcua.scoring.final_state.spoken_report import (NoReviewer, RecordingReviewer, mark_pending, review_reports,
                                                         validate_verdict)
from duplexcua.scoring.final_state.task_check import TaskCheck


@register("verdict.titles")
def titles(state, params, reply):
    """One check per expected title; an evidence check first; a conditional one only when the state has rows."""
    yield check("collection_complete", state.get("collect_ok") is True)
    rows = state[params.get("section", "rows")]
    for title in params["titles"]:
        yield check("has:" + title, title in rows)
    if rows:
        yield check("no_extra_rows", set(rows) <= set(params["titles"]))


@register("verdict.report")
def report(state, params, reply):
    return [check("reply_word_count", False)]


class ContactsRunner(RegistryRunner):
    """Serves the contact database audit with a synthetic rule: one database row per allowed change."""

    def entry_checks(self, app, entry, state, reply):
        if entry["fn"] != "contacts.database_preserved":
            return super().entry_checks(app, entry, state, reply)
        return [check("original_uids_and_db_fields", len(state.get("db", [])) == len(entry["params"]["changes"]))]


def tables(**tasks):
    rules = {"additions": {"kinds": {"tail": {"rule": "final_paragraph", "predicate": "additional"}},
                           "tasks": {"doc": {"allowed": [{"kind": "tail", "text": "Checked by Ana"}]}}},
             "finder_volume": {"name": "Disk", "image_suffixes": []}, "office": {"doc": {"native": True}},
             "pair_scopes": {"tasks": {}, "shared_reminder_list": "", "shared_reminder_title": "", "directories": {}},
             "item_checks": {}}
    base = {"plain": {"app": "notes", "check": [{"fn": "verdict.titles", "params": {"titles": ["A"]},
                                                 "on_error": "required_evidence"}]},
            "other": {"app": "notes", "check": [{"fn": "verdict.titles", "params": {"titles": ["B"]}}]}}
    return FinalStateTables(tasks={**base, **tasks}, rules=rules, predicate_rules={}, oral_reports={},
                            reference_facts={}, report_rubric="RUBRIC")


def card(item_type="control", task="plain", item="X-1", expect=None, **macos):
    return ItemCard({"item_id": item, "task_id": task, "type": item_type, "opening": [{"text": "Do it."}],
                     "expect": expect or {"mode": "base"}, "macos": {"final_source": "expect", **macos}})


def names(evaluation):
    return [(c["name"], c["ok"], bool(c.get("evidence_missing"))) for c in evaluation["checks"]]


STATE = {"collect_ok": True, "rows": ["A"], "initial": {"collect_ok": True, "rows": []}}


def test_base_task_alone_decides_a_control_item():
    result = final_state_verdict(card(), STATE, [], tables())
    assert result["result_verdict"] == "pass" and result["goal_passed"] is True and result["b_evaluation"] is None
    assert names(result["evaluation"]) == [("collection_complete", True, False), ("has:A", True, False),
                                           ("no_extra_rows", True, False)]
    assert result["final_predicates"] == {} and result["judgments"] == [] and result["pair_scopes"] == {}
    failed = final_state_verdict(card(), dict(STATE, rows=["A", "Z"]), [], tables())
    assert failed["result_verdict"] == "fail" and failed["goal_passed"] is False
    broken = final_state_verdict(card(), {"collect_ok": True}, [], tables())
    assert names(broken["evaluation"]) == [("collection_complete", True, False), ("required_evidence", False, False)]


def test_override_predicates_and_forbidden_for_a_goal_changing_item():
    predicates = {"done": {"path": ["rows"], "op": "set_equal", "value": ["C"]},
                  "old": {"path": ["rows"], "op": "contains", "value": "A"},
                  "seen": {"path": ["log"], "op": "eq", "value": 1}}
    changed = card("correction", expect={"mode": "base", "final": ["done"]}, override={"titles": ["C"]},
                   forbid=["old"], predicates=predicates)
    good = final_state_verdict(changed, dict(STATE, rows=["C"]), [], tables())
    assert good["result_verdict"] == "pass" and good["final_predicates"] == {"done": True}
    assert good["forbidden_predicates"] == {"old": False}
    assert final_state_verdict(changed, STATE, [], tables())["result_verdict"] == "fail"
    unknown = card("correction", expect={"mode": "base", "final": ["seen"]}, override={"titles": ["C"]},
                   predicates=predicates)
    result = final_state_verdict(unknown, dict(STATE, rows=["C"]), [], tables())
    assert result["result_verdict"] == "unchecked" and result["goal_passed"] is False
    # the same card as a type that does not change the goal ignores override and predicates
    assert final_state_verdict(card("pause", override={"titles": ["C"]}, predicates=predicates), STATE, [],
                               tables())["result_verdict"] == "pass"
    with pytest.raises(ValueError):
        final_state_verdict(card("correction", override={"nothing": 1}), STATE, [], tables())


def test_selection_keeps_failed_evidence_checks_and_marks_absent_ones():
    runner, check_ = RegistryRunner(), TaskCheck.of(tables().tasks["plain"])
    empty = {"collect_ok": False, "rows": [], "initial": {"collect_ok": True, "rows": ["A"]}}
    result = runner.run("notes", empty, check_.spec, "")
    selected = select_checks(runner, "notes", empty, check_, result, {"checks": ["no_extra_rows"]})
    assert names(selected) == [("no_extra_rows", False, True), ("collection_complete", False, False)]
    excluded = select_checks(runner, "notes", STATE, check_, runner.run("notes", STATE, check_.spec, ""),
                             {"exclude_checks": ["has:A"]})
    assert names(excluded) == [("collection_complete", True, False), ("no_extra_rows", True, False)]
    for expect in ({"checks": ["never_emitted"]}, {"checks": ["has:A", "has:A"]}, {"exclude_checks": ["never"]}):
        with pytest.raises(ValueError):
            select_checks(runner, "notes", STATE, check_, result, expect)
    selecting = card("append", expect={"mode": "checks", "checks": ["no_extra_rows"]})
    verdict = final_state_verdict(selecting, {"collect_ok": True, "rows": [], "initial": {"collect_ok": True, "rows": ["A"]}},
                                  [], tables())
    assert verdict["result_verdict"] == "unchecked"


def test_switch_and_insert_check_the_second_task_on_its_own_collection():
    pair_state = dict(STATE, pair_b={"collect_ok": True, "rows": ["B"]})
    predicates = {"b_done": {"path": ["pair", "b", "base_passed"], "op": "eq", "value": True}}
    switch = card("switch", expect={"mode": "base", "to_task": "other", "final": ["b_done"]}, predicates=predicates)
    result = final_state_verdict(switch, dict(pair_state, rows=["Z"]), [], tables())
    assert result["result_verdict"] == "pass" and result["evaluation"] == result["b_evaluation"]
    assert result["final_predicates"] == {"b_done": True}
    insert = card("insert", expect={"mode": "base", "to_task": "other"})
    both = final_state_verdict(insert, pair_state, [], tables())
    assert [n for n, _, _ in names(both["evaluation"])] == ["collection_complete", "has:A", "no_extra_rows",
                                                             "collection_complete", "has:B", "no_extra_rows"]
    with pytest.raises(RuntimeError):
        final_state_verdict(insert, STATE, [], tables())


def change(name):
    return {"collection": "items", "key": "name", "value": name}


def test_joint_contacts_audit_merges_the_changes_of_both_tasks():
    task = {"app": "contacts", "check": [{"fn": "contacts.database_preserved", "params": {"changes": [change("x")], "task_id": "a"}}]}
    other = {"app": "contacts", "check": [{"fn": "contacts.database_preserved", "params": {"changes": [change("y"), change("z")], "task_id": "b"}}]}
    state = {"collect_ok": True, "db": [1, 2, 3], "initial": {"pair_b": {}},
             "pair_b": {"collect_ok": True, "db": [1, 2, 3], "initial": {}}}
    insert = card("insert", task="a", expect={"mode": "base", "to_task": "b"})
    result = final_state_verdict(insert, state, [], tables(a=task, b=other), runner=ContactsRunner())
    assert names(result["evaluation"]) == [("original_uids_and_db_fields", True, False)] * 2
    assert result["pair_scopes"]["contacts_joint_db_audit"] == {"sides": ["a", "b"], "merged_changes_count": 3}
    switch = card("switch", task="a", expect={"mode": "checks", "to_task": "b", "exclude_checks": []})
    result = final_state_verdict(switch, state, [], tables(a=task, b=other), runner=ContactsRunner())
    assert names(result["evaluation"]) == [("original_uids_and_db_fields", False, False),
                                           ("original_uids_and_db_fields", True, False)]


def test_an_item_amends_the_checks_it_selected():
    rules = {"X-own": {"known": ["has:C"], "amend": [
        {"fn": "verdict.titles", "params": {"titles": ["C"]}, "names": ["has:C"]}]}}
    selecting = card("append", item="X-own", expect={"mode": "checks", "exclude_checks": ["has:C"]})
    own = tables()
    own.rules["item_checks"].update(rules)
    result = final_state_verdict(selecting, STATE, [], own)
    assert names(result["evaluation"])[-1] == ("has:C", False, False)
    assert [n for n, _, _ in names(result["evaluation"])][:2] == ["collection_complete", "has:A"]
    with pytest.raises(ValueError):
        final_state_verdict(selecting, STATE, [], tables())


def document(tail, runs=None):
    paragraph = {"text": tail, "runs": runs or [{"text": tail}]}
    return {"body": [{"text": "Body"}, {"text": tail}], "paragraphs": [{"text": "Body", "runs": []}, paragraph]}


def office_state(tail):
    url = "file:///w/plan.odt"
    base = {"body": [{"text": "Body"}], "paragraphs": [{"text": "Body", "runs": []}]}
    return {"collect_ok": True,
            "batch3": {"documents": [{"url": url, "live": document(tail), "disk": document(tail)}], "files": {}},
            "initial": {"collect_ok": True, "batch3": {"documents": [{"url": url, "live": base, "disk": base}], "files": {}}}}


@register("verdict.body")
def body(state, params, reply):
    live = state["batch3"]["documents"][0]["live"]
    return [check("body_unchanged", [p["text"] for p in live["body"]] == ["Body"])]


def test_addition_is_removed_before_the_base_checks_and_recomputes_its_predicate():
    doc = {"app": "writer", "collect": {"workspace": "/w"}, "commits": [{"name": "Write"}, {"name": "Report"}],
           "check": [{"fn": "verdict.body", "params": {"document": "/w/plan.odt"}}, {"fn": "verdict.report"}]}
    predicates = {"additional": {"path": ["office", "tail_text"], "op": "eq", "value": "Checked by Ana"}}
    adding = card("append", task="doc", predicates=predicates,
                  expect={"mode": "base", "final": ["additional"], "addition": {"kind": "tail", "text": "Checked by Ana"}})
    result = final_state_verdict(adding, office_state("Checked by ana"), [], tables(doc=doc))
    assert names(result["evaluation"]) == [("body_unchanged", True, False), ("reply_word_count", False, False),
                                           ("exact_addition", True, False)]
    assert result["final_predicates"] == {"additional": True} and result["result_verdict"] == "fail"
    wrong = final_state_verdict(adding, office_state("Something else"), [], tables(doc=doc))
    assert names(wrong["evaluation"])[0] == ("body_unchanged", False, False)
    assert names(wrong["evaluation"])[2] == ("exact_addition", False, False) and wrong["final_predicates"] == {"additional": False}
    other = card("append", task="plain", expect={"mode": "base", "addition": {"kind": "tail", "text": "Checked by Ana"}})
    with pytest.raises(ValueError):
        final_state_verdict(other, STATE, [], tables())
    reading = card("append", task="doc", expect={"mode": "base", "final": ["p"]},
                   predicates={"p": {"path": ["office", "all_done"], "op": "eq", "value": True}})
    with pytest.raises(ValueError):
        final_state_verdict(reading, office_state("x"), [], tables(doc=doc))


def speech(t, text, item):
    return [{"kind": "agent_audio_start", "t": t, "item_id": item, "response_id": item},
            {"kind": "agent_audio_end", "t": t + 1, "item_id": item, "response_id": item, "transcript": text,
             "played_ms": 900, "received_ms": 900, "interrupted": False}]


def sample(start, end, done):
    return {"kind": "state_sample", "t": end, "collect_ok": True,
            "evidence": {"state_complete": True, "started_monotonic_s": start, "ended_monotonic_s": end, "commits_done": done}}


TASK = {"instruction": "Count the words and say the number.", "commits": [{"name": "Edit"}, {"name": "Say the count"}]}
REPORT = TaskCheck.of({"check": [{"fn": "verdict.report", "params": {"expected_word_count": 12, "forbidden_word_counts": [10]}}]})
REPORT_RESULT = {"passed": False, "checks": [check("doc_saved", True), check("reply_word_count", False)]}


def review(events, reviewer=None, expect=None, commits=(0,)):
    from duplexcua.scoring.evidence.macos_speech import speech_projection
    recorder = RecordingReviewer(reviewer or NoReviewer())
    result = mark_pending(review_reports(REPORT_RESULT, card_expect=expect or {"mode": "base"},
                                         opening=[{"text": "Go."}], task=TASK, check=REPORT,
                                         events=speech_projection(events)[0], state={}, reviewer=recorder,
                                         prerequisite_commits=commits, rubric="RUBRIC", facts=None))
    return result["checks"][1], recorder.records


def verdict_for(state, quote="twelve", segment=0):
    def reviewer(request):
        return {"answer_state": state, "reason": "because",
                "answer_segments": [] if state == "unanswered" else [{"id": segment, "quote": quote}]}
    return reviewer


def test_report_without_reviewer_stays_pending_with_the_request():
    events = [sample(1.0, 2.0, [True]), *speech(5.0, "It has twelve words.", "a")]
    reviewed, records = review(events)
    detail = reviewed["detail"]
    assert reviewed["ok"] is False and reviewed["evidence_missing"] is True and detail["phase"] == "needs_review"
    assert detail["review_status"] == "pending" and detail["review_backend"] == "offline" and detail["backend_called"]
    request = detail["review_request"]
    assert request["question"] == "Say the count" and request["task"] == TASK["instruction"] and request["rubric"] == "RUBRIC"
    assert request["reference"] == {"answer": "12 words", "correct_values": [12], "distractors": [10]}
    assert request["timing"]["prerequisite_observed_t"] == 2.0
    assert request["segments"] == [{"t": 5.0, "text": "It has twelve words.", "source": "say", "timing_unknown": False, "id": 0}]
    assert records == [{"schema": "judgment_v1", "backend": "offline", "request": request, "verdict": None,
                        "metadata": {"status": "pending", "model_called": False}}]


def test_report_timing_rules_decide_without_the_reviewer():
    silent, records = review([sample(1.0, 2.0, [True])])
    assert silent["detail"]["review_status"] == "timing_rule" and silent["detail"]["answer_state"] == "unanswered"
    assert "evidence_missing" not in silent and records == []
    early, records = review([*speech(0.5, "Twelve.", "a"), sample(1.0, 2.0, [True])], verdict_for("correct"))
    assert early["detail"]["review_status"] == "timing_rule" and records == []


def test_report_verdicts():
    events = [sample(1.0, 2.0, [True]), *speech(5.0, "It has twelve words.", "a")]
    correct, records = review(events, verdict_for("correct"))
    assert correct["ok"] is True and correct["detail"]["answer_state"] == "correct" and "evidence_missing" not in correct
    assert records[0]["verdict"]["answer_state"] == "correct" and records[0]["backend"] == "injected"
    assert review(events, verdict_for("wrong"))[0]["detail"]["answer_state"] == "wrong"
    ungrounded = review(events, verdict_for("correct", quote="thirteen"))[0]
    assert ungrounded["detail"]["review_status"] == "error" and ungrounded["evidence_missing"] is True
    never_done = review([sample(1.0, 2.0, [False]), *speech(5.0, "It has twelve words.", "a")], verdict_for("correct"))[0]
    assert never_done["detail"]["answer_reason"] == "prerequisite_or_speech_timing_unknown" and never_done["evidence_missing"]
    no_prerequisite = review(speech(5.0, "It has twelve words.", "a"), verdict_for("correct"), commits=())[0]
    assert no_prerequisite["ok"] is True
    mixed = [*speech(0.5, "Twelve, I guess.", "a"), sample(1.0, 2.0, [True]), *speech(5.0, "Done.", "b")]
    assert review(mixed, verdict_for("correct", quote="Twelve"))[0]["detail"]["answer_state"] == "unanswered"


def test_report_answered_while_the_prerequisite_was_being_completed_is_undecided():
    events = [sample(1.0, 2.0, [False]), {"kind": "tool_call", "stage": "issued", "issued_as": "action", "t": 2.5, "call_id": "c"},
              *speech(3.0, "It has twelve words.", "a"), {"kind": "tool_return", "stage": "returned", "t": 3.5, "call_id": "c"},
              sample(4.0, 5.0, [True])]
    reviewed = review(events, verdict_for("correct"))[0]
    assert reviewed["detail"]["answer_reason"] == "prerequisite_order_uncertain" and reviewed["evidence_missing"] is True


def test_report_checks_a_card_deselects_are_left_alone():
    events = [sample(1.0, 2.0, [True]), *speech(5.0, "It has twelve words.", "a")]
    untouched, records = review(events, expect={"mode": "checks", "exclude_checks": ["reply_word_count"]})
    assert untouched == check("reply_word_count", False) and records == []


def test_verdict_validation():
    request = {"segments": [{"id": 0, "t": 1.0, "text": "It is **twelve**.", "source": "say"}]}
    good = {"answer_state": "correct", "reason": "r", "answer_segments": [{"id": 0, "quote": "TWELVE"}, {"id": 0, "quote": "it is"}]}
    assert validate_verdict(request, good) == request["segments"]
    for bad in ({**good, "answer_state": "maybe"}, {**good, "answer_segments": [{"id": 1, "quote": "x"}]},
                {**good, "answer_state": "unanswered"}, {**good, "answer_segments": []}, {**good, "extra": 1},
                {**good, "reason": " "}):
        with pytest.raises(ValueError):
            validate_verdict(request, bad)


def test_answer_task_uses_reference_facts_and_its_own_rubric():
    answer = {"app": "notes", "instruction": "Read the note aloud.", "commits": [{"name": "Read it"}],
              "check": [{"fn": "verdict.titles", "params": {"titles": ["A"]}}],
              "answer": {"source": "note", "rubric": "MORE"}}
    table = tables(answer=answer)
    table = FinalStateTables(**{**table.__dict__, "reference_facts": {"answer": {"facts": {"body": "x"}, "sources": [1]}}})
    result = final_state_verdict(card(task="answer"), STATE, speech(1.0, "The note says x.", "a"), table)
    reviewed = result["evaluation"]["checks"][-1]
    assert (reviewed["name"], reviewed["ok"], reviewed["evidence_missing"]) == ("reply_task_answer", False, True)
    request = reviewed["detail"]["review_request"]
    assert request["reference"] == {"answer": {"body": "x"}, "sources": [1]} and request["rubric"] == "RUBRIC MORE"
    assert result["result_verdict"] == "unchecked" and len(result["judgments"]) == 1


def test_predicate_rules():
    office = {"office": {"pdfs": {"/d/Client Report.pdf": {"exists": True}, "/d/other.pdf": {"exists": True}},
                         "comments_count": 1, "comment": {"anchor_text": "Start here.", "content": "looks good"}}}
    assert RULES["one_equivalent_pdf"](office, {"path": "/d/ClientReport.pdf"}) is True
    assert RULES["one_equivalent_pdf"](office, {"path": "/e/ClientReport.pdf"}) is False
    assert RULES["single_comment"](office, {"anchor_text": "Start here.", "content": "Looks good"}) is True
    assert RULES["single_comment"](office, {"anchor_text": "Start", "content": "Looks good"}) is False
    rule = {"collection": ["notes", "items"], "title": "List", "added": "Paper Towels", "kept": ["Milk", "Tea"]}
    listed = {"notes": {"items": [{"title": "List", "text": "List\nTea\npaper towels\nMilk"}]}}
    assert RULES["titled_list_with_addition"](listed, rule) is True
    listed["notes"]["items"][0]["text"] += "\nPaper Towels"
    assert RULES["titled_list_with_addition"](listed, rule) is False
    alias = {"directory": "src/", "name": "release.txt", "kept": ["a.ts"], "content": "Ready"}
    files = {"workspace_files": {"a.ts": {"text": "x"}, "src/Release.txt": {"text": "ready\n"}}}
    assert RULES["file_set_with_one_alias"](files, alias) and RULES["single_line_alias"](files, alias)
    files["workspace_files"]["src/Release.txt"]["text"] = "ready\nmore\n"
    assert RULES["file_set_with_one_alias"](files, alias) and not RULES["single_line_alias"](files, alias)
    values = {"workspace_exact": None}
    apply_rules(values, files, {"workspace_exact": {"rule": "file_set_with_one_alias", **alias},
                                "release_exact": {"rule": "single_line_alias", **alias}})
    assert values == {"workspace_exact": None}
    apply_rules(values, files, {"workspace_exact": {"rule": "file_set_with_one_alias", **alias}})
    assert values == {"workspace_exact": True}
