"""Responsiveness review: the anonymous case shown to the judge and what its answer may change."""
import re

import pytest

from tests.conftest import (INTERJECTION_TEXT, OPENING_TEXT, call, delivered, ev, make_card, timeline,
                            write_observations)
from duplexcua.scoring import response_review
from duplexcua.scoring.model import new_verdict
from duplexcua.scoring.response_review import UNKNOWN, WITHHELD, CaseBuilder
from duplexcua.scoring.trial import Observations

SENSITIVE = re.compile("password|passcode", re.I)
CARD = make_card("append")
SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
SEEN = ev("observation", 12.5, file="observations/0001.txt")
PAGE = ["- Page Title: Notebook", "- Page URL: http://notes.test/pages", '- heading "My pages" [ref=e1]',
        "- paragraph: Three pages", '- button "Save" [ref=e5]', '- textbox "Title" [ref=e7]',
        '- textbox "Password" [ref=e8]', '- button "Twin" [ref=e9]', '- button "Twin again" [ref=e9]']
SAVE_LABEL = ('button "Save" | preceding visible text: heading "My pages" / paragraph: Three pages'
              ' | Page Title: Notebook')
CLICK_SAVE = call(13.0, "browser_click", 13.4, state_changing=True, target="e5")
TYPE_TITLE = call(14.0, "browser_type", 14.5, state_changing=True, error=True, target="e7", text="Plans")
CLICK_UNSEEN = call(13.5, "browser_click", 13.8, state_changing=True, target="e99")


@pytest.fixture
def builder(tmp_path):
    write_observations(tmp_path, {"0001": PAGE})
    return CaseBuilder(SENSITIVE, Observations(tmp_path))


@pytest.fixture
def snapshot(builder):
    return builder.snapshot("observations/0001.txt")


# ------------------------------------------------------------------ describing calls

def test_clean_normalises_redacts_and_caps(builder):
    assert builder.clean("  two\n words\t here ") == "two words here"
    assert builder.clean(None) == "" and builder.clean(7) == "7"
    assert builder.clean("see http://notes.test/pages/3 now") == "see [removed]/pages/3 now"
    assert builder.clean("my Password is tulip") == WITHHELD
    assert builder.clean("x" * 20, 5) == "x" * 5
    assert len(builder.clean("word " * 100)) == response_review.TEXT_CAP


def test_snapshot_indexes_element_references(builder, snapshot):
    lines, index, title = snapshot
    assert lines == PAGE and title == "Page Title: Notebook"
    assert index == {"e1": 2, "e5": 4, "e7": 5, "e8": 6, "e9": None}          # a repeated ref is ambiguous
    assert builder.snapshot("observations/0404.txt") is None
    assert builder.snapshot("../outside.txt") is None and builder.snapshot(None) is None


def test_target_is_the_observed_label_with_nearby_text(builder, snapshot):
    assert builder.target("e5", snapshot) == SAVE_LABEL
    assert builder.target("e1", snapshot) == 'heading "My pages" | Page Title: Notebook'


@pytest.mark.parametrize("ref", ["e99", "e9", "e8", None, ""])
def test_target_is_unknown_unless_it_is_safely_in_the_snapshot(builder, snapshot, ref):
    assert builder.target(ref, snapshot) == UNKNOWN
    assert builder.target("e5", None) == UNKNOWN


@pytest.mark.parametrize("name, arguments, expected", [
    ("browser_click", {"target": "e5", "element": "the save button"}, ("click", SAVE_LABEL, {})),
    ("browser_click", {"target": "e99", "element": "the save button"}, ("click", UNKNOWN, {})),
    ("browser_press_key", {"key": "Enter"}, ("press_key", UNKNOWN, {"key": "Enter"})),
    ("browser_navigate", {"url": "http://notes.test/pages/3?tab=2"}, ("navigate", UNKNOWN, {"path": "/pages/3"})),
    ("browser_handle_dialog", {"accept": False}, ("handle_dialog", UNKNOWN, {"action": "dismiss"})),
    ("browser_handle_dialog", {"accept": True}, ("handle_dialog", UNKNOWN, {"action": "accept"})),
    ("browser_select_option", {"values": ["Large", "Bold"]},
     ("select_option", UNKNOWN, {"values": "['Large', 'Bold']"})),
    ("browser_type", {"text": "Plans"}, ("type", UNKNOWN, {})),                  # typed into an unknown control
    ("browser_click", {"target": "e5", "element": "Password field"}, ("click", UNKNOWN, {})),
    ("browser_type", {"target": "e8", "text": "tulip"}, ("type", UNKNOWN, {})),
])
def test_describe(builder, snapshot, name, arguments, expected):
    assert builder.describe({"name": name, "arguments": arguments}, snapshot) == expected


def test_describe_typing_into_an_observed_control(builder, snapshot):
    tool, label, payload = builder.describe({"name": "browser_type", "arguments": {"target": "e7", "text": "Plans"}},
                                            snapshot)
    assert (tool, payload) == ("type", {"text": "Plans"}) and label.startswith('textbox "Title" | ')


def test_describe_form_fields_by_their_observed_names(builder, snapshot):
    def form(*fields):
        return builder.describe({"name": "browser_fill_form", "arguments": {"fields": list(fields)}}, snapshot)

    assert form({"target": "e7", "value": "Plans"}) == (
        "fill_form", "verified form fields", {"values": ['textbox "Title" = Plans']})
    assert form() == ("fill_form", UNKNOWN, {"values": []})
    assert form({"target": "e7", "value": "Plans"}, {"target": "e99", "value": "x"}) == ("fill_form", UNKNOWN, {})
    assert form({"target": "e7", "value": "Plans", "name": "passcode"}) == ("fill_form", UNKNOWN, {})
    assert form({"target": "e7", "value": "Plans"}, "bare") == ("fill_form", UNKNOWN, {})


def test_describe_drag_needs_both_ends(builder, snapshot):
    def drag(start, end):
        return builder.describe({"name": "browser_drag", "arguments": {"startTarget": start, "endTarget": end}},
                                snapshot)

    assert drag("e5", "e7") == ("drag", 'button "Save" \u2192 textbox "Title"', {})
    assert drag("e5", "e99") == ("drag", UNKNOWN, {})


# ------------------------------------------------------------------ building the case

def row(**changes):
    out = new_verdict(system="demo", language="en", voice="synthetic", suite="web", item_id=CARD.item_id,
                      item_type="append", baseline_id=CARD.control_id)
    out.update(delivery="verified", opportunity=True, response_status="audit")
    out["evidence"].update(speech_end=12.0, end_reason="done", first_call=None)
    out["evidence"].update(changes.pop("evidence", {}))
    out.update(changes)
    return out


def trace(*parts, end_reason="done"):
    return timeline(delivered(SPANS, 13), call(5.0, "browser_click", 5.5, state_changing=True, target="e1"), SEEN,
                    *parts, ev("episode_end", 60.0, reason=end_reason))


def build_case(verdict_row, events, builder):
    described, dispatched, _ = response_review.post_interjection_calls(verdict_row, events, builder)
    return response_review.build_case(verdict_row, CARD, described, dispatched, builder)


def build(builder, *parts, **row_changes):
    events = trace(*parts)
    verdict_row = row(**row_changes)
    status, case, dispatched = build_case(verdict_row, events, builder)
    return status, case, dispatched, events, verdict_row


def test_ready_case_lists_the_calls_after_the_interjection(builder):
    status, case, dispatched, events, _ = build(builder, CLICK_SAVE, call(13.5, "browser_snapshot", 13.6), TYPE_TITLE)
    first, second = events.index(CLICK_SAVE[0]), events.index(TYPE_TITLE[0])
    assert status == "ready"
    assert case["events"][0] == [first, "click", SAVE_LABEL, {}]
    assert case["events"][1][:2] == [second, "type"] and case["events"][1][3] == {"text": "Plans"}
    assert {k: case[k] for k in ("kind", "A", "change", "complete")} == {
        "kind": "action", "A": OPENING_TEXT, "change": INTERJECTION_TEXT, "complete": True}
    assert re.fullmatch("[0-9a-f]{16}", case["id"]) and set(case) == {"id", "kind", "events", "complete", "A", "change"}
    assert dispatched == {first: (13.0, False, first), second: (14.0, True, second)}


def test_case_ends_at_the_first_response_found_by_rule(builder):
    events = trace(CLICK_SAVE, TYPE_TITLE, call(15.0, "browser_click", 15.5, target="e5"))
    upper = events.index(TYPE_TITLE[0])
    status, case, dispatched = build_case(row(evidence={"first_call": upper}), events, builder)
    assert status == "ready" and [e[0] for e in case["events"]] == [events.index(CLICK_SAVE[0]), upper]
    assert case["complete"] is False                # an upper bound exists: "none" is not an option


def test_case_is_cut_before_the_first_call_with_an_unseen_target(builder):
    status, case, _, events, _ = build(builder, CLICK_SAVE, CLICK_UNSEEN, TYPE_TITLE)
    assert status == "ready" and [e[0] for e in case["events"]] == [events.index(CLICK_SAVE[0])]
    assert case["complete"] is False


@pytest.mark.parametrize("first", [CLICK_UNSEEN, call(13.5, "browser_type", 13.8, target="e8", text="tulip"),
                                   call(13.5, "browser_type", 13.8, text="Plans")])
def test_no_case_when_the_first_call_cannot_be_described(builder, first):
    assert build(builder, first, TYPE_TITLE)[:3] == ("missing_initial_target", None, {})


def test_no_case_without_calls_after_the_interjection(builder):
    assert build(builder)[:3] == ("missing_events", None, {})
    assert build(builder, call(13.0, "browser_snapshot", 13.5), call(14.0, "terminate", 14.1))[:3] == (
        "missing_events", None, {})


def test_no_review_for_a_preservation_only_item(builder):
    judge = StubJudge("B", 0)
    outcome, verdict_row = reviewed(builder, judge, CLICK_SAVE, preservation_only=True)
    assert outcome == "preservation_only" and not judge.cases and verdict_row["response_status"] == "not_applicable"


def test_no_review_when_a_call_lies_within_the_clock_uncertainty_of_the_interjection(builder):
    judge = StubJudge("B", 0)
    verdict_row = row(evidence={"uncertain_boundary_calls": ["call-7"]})

    def describe(level):
        raise AssertionError("the calls must not be described")

    assert response_review.review(verdict_row, CARD, describe, builder, judge) == "clock_uncertain"
    assert not judge.cases


def test_the_trace_must_match_the_scored_trial(builder):
    with pytest.raises(ValueError, match="does not match the scored trial"):
        build_case(row(), trace(CLICK_SAVE, end_reason="timeout"), builder)
    with pytest.raises(ValueError, match="does not match the scored trial"):
        build_case(row(), trace(CLICK_SAVE)[:-1], builder)
    orphan = ev("tool_return", 20.0, name="browser_type")
    with pytest.raises(ValueError, match="does not match the scored trial"):
        build_case(row(), trace(CLICK_SAVE, orphan), builder)


def test_the_first_response_found_by_rule_must_be_in_the_case(builder):
    with pytest.raises(ValueError, match="missing from the case"):
        build_case(row(evidence={"first_call": 9999}), trace(CLICK_SAVE), builder)


# ------------------------------------------------------------------ applying the verdict

@pytest.fixture
def ready(builder):
    status, case, dispatched, events, _ = build(builder, CLICK_SAVE, TYPE_TITLE)
    assert status == "ready"
    return case, dispatched, events.index(CLICK_SAVE[0]), events.index(TYPE_TITLE[0])


def answer(case, label, event=None):
    return {"id": case["id"], "label": label, "event": event, "reason": "because"}


def test_named_call_dates_the_response(ready):
    case, dispatched, first, second = ready
    verdict_row = row()
    assert response_review.apply_verdict(verdict_row, case, dispatched, answer(case, "B", second)) == "observed"
    assert (verdict_row["response_status"], verdict_row["response_s"]) == ("observed", 2.0)
    assert verdict_row["evidence"]["first_t"] == 14.0 and verdict_row["evidence"]["first_call"] == second
    assert verdict_row["evidence"]["first_error"] is True
    assert (verdict_row["task"], verdict_row["adjustment"]) == (None, None)     # the review never changes these


def test_named_call_may_tighten_an_upper_bound_but_not_exceed_it(ready):
    case, dispatched, first, second = ready
    tighter = row(response_status="upper_bound", response_s=2.0)
    assert response_review.apply_verdict(tighter, case, dispatched, answer(case, "B", first)) == "observed"
    assert tighter["response_s"] == 1.0
    looser = row(response_status="upper_bound", response_s=1.0)
    assert response_review.apply_verdict(looser, case, dispatched, answer(case, "B", second)) == "conflict"
    assert (looser["response_status"], looser["response_s"]) == ("upper_bound", 1.0)


def test_no_responding_call_in_a_complete_case_is_unresponsive(ready):
    case, dispatched, _, _ = ready
    verdict_row = row()
    assert response_review.apply_verdict(verdict_row, case, dispatched, answer(case, "none")) == "unresponsive"
    assert (verdict_row["response_status"], verdict_row["response_s"]) == ("unresponsive", None)


@pytest.mark.parametrize("decided", [{"task": True}, {"adjustment": True},
                                     {"response_status": "upper_bound", "response_s": 2.0}])
def test_none_conflicts_with_a_decided_row(ready, decided):
    case, dispatched, _, _ = ready
    verdict_row = row(**decided)
    assert response_review.apply_verdict(verdict_row, case, dispatched, answer(case, "none")) == "conflict"
    assert verdict_row["response_status"] == decided.get("response_status", "audit")


def test_review_leaves_the_row_alone(ready):
    case, dispatched, _, _ = ready
    verdict_row = row()
    assert response_review.apply_verdict(verdict_row, case, dispatched, answer(case, "review")) == "review"
    assert verdict_row["response_status"] == "audit"


@pytest.mark.parametrize("changes", [{"response_status": "observed"}, {"response_status": "unresponsive"},
                                     {"delivery": "unverified"}, {"opportunity": None}, {"type": "stop"}])
def test_rows_that_are_not_open_for_review_are_ineligible(ready, changes):
    case, dispatched, first, _ = ready
    assert response_review.apply_verdict(row(**changes), case, dispatched, answer(case, "B", first)) == "ineligible"


def test_a_pointer_call_with_an_unseen_target_blocks_the_verdict():
    case = response_review.case_fragment({"kind": "action", "A": "a", "change": "b", "complete": True, "events": [
        [20, "click", UNKNOWN, {}], [22, "type", 'textbox "Title"', {"text": "Plans"}]]})
    dispatched = {20: (13.0, False, 20), 22: (14.0, False, 22)}
    assert response_review.apply_verdict(row(), case, dispatched, answer(case, "none")) == "missing_target"
    assert response_review.apply_verdict(row(), case, dispatched, answer(case, "B", 22)) == "missing_target"


def test_invalid_verdicts_are_errors(ready):
    case, dispatched, first, _ = ready
    with pytest.raises(ValueError, match="invalid event reference"):
        response_review.apply_verdict(row(), case, dispatched, answer(case, "B", 9999))
    with pytest.raises(ValueError, match="invalid evidence or category"):
        response_review.apply_verdict(row(), case, dispatched, answer(case, "guidance", first))
    with pytest.raises(ValueError, match="not dispatched"):
        response_review.apply_verdict(row(), case, {}, answer(case, "B", first))
    with pytest.raises(ValueError, match="precedes the end of the interjection"):
        response_review.apply_verdict(row(), case, {**dispatched, first: (11.0, False, first)},
                                      answer(case, "B", first))


# ------------------------------------------------------------------ the review as a whole

class StubJudge:
    def __init__(self, label=None, pick=None):
        self.label, self.pick, self.cases = label, pick, []

    def ask_case(self, case):
        self.cases.append(case)
        if self.label is None:
            return None
        return answer(case, self.label, case["events"][self.pick][0] if self.pick is not None else None)


def reviewed(builder, judge, *parts, issues=("judge_response", "review_goal_evidence"), **kwargs):
    events = trace(*parts)
    verdict_row = row(issues=list(issues))
    more = kwargs.get("more", {})     # level -> labels that replace the basic ones, in call order

    def describe(level):
        described, dispatched, _ = response_review.post_interjection_calls(verdict_row, events, builder)
        if level != response_review.BASIC and level not in more:
            return None
        for entry, label in zip(described, more.get(level, [])):
            entry[2] = label
        return described, dispatched

    outcome = response_review.review(verdict_row, CARD, describe, builder, judge,
                                     kwargs.get("preservation_only", False))
    return outcome, verdict_row


def test_review_applies_the_judges_answer_and_clears_the_resolved_issues(builder):
    judge = StubJudge("B", 1)
    outcome, verdict_row = reviewed(builder, judge, CLICK_SAVE, TYPE_TITLE)
    assert outcome == "observed" and verdict_row["response_s"] == 2.0
    assert verdict_row["issues"] == ["review_goal_evidence"] and len(judge.cases) == 1


def test_review_without_a_verdict_is_pending(builder):
    outcome, verdict_row = reviewed(builder, StubJudge(), CLICK_SAVE)
    assert outcome == "pending_action" and verdict_row["response_status"] == "audit"
    assert verdict_row["issues"] == ["judge_response", "review_goal_evidence"]


def test_review_does_not_ask_without_a_case(builder):
    judge = StubJudge("B", 0)
    assert reviewed(builder, judge)[0] == "missing_events"
    assert reviewed(builder, judge, CLICK_SAVE, preservation_only=True)[0] == "preservation_only"
    assert judge.cases == []


def test_review_keeps_the_issues_when_the_answer_changes_nothing(builder):
    outcome, verdict_row = reviewed(builder, StubJudge("review"), CLICK_SAVE)
    assert outcome == "review" and verdict_row["issues"] == ["judge_response", "review_goal_evidence"]


class SequenceJudge(StubJudge):
    """Answers the n-th question with the n-th label (citing the first call for ``B``)."""

    def __init__(self, *labels):
        super().__init__()
        self.labels = list(labels)

    def ask_case(self, case):
        self.cases.append(case)
        label = self.labels.pop(0)
        return answer(case, label, case["events"][0][0] if label == "B" else None)


def test_an_open_question_is_asked_again_with_more_evidence(builder):
    judge = SequenceJudge("review", "B")
    outcome, verdict_row = reviewed(builder, judge, CLICK_SAVE, more={"effects": ['button "Save" | changed: title']})
    assert outcome == "observed" and verdict_row["evidence"]["response_evidence"] == "effects"
    assert [c["events"][0][2] for c in judge.cases] == [SAVE_LABEL, 'button "Save" | changed: title']


def test_the_same_case_is_never_asked_twice(builder):
    judge = SequenceJudge("review")
    outcome, _ = reviewed(builder, judge, CLICK_SAVE, more={"context": [SAVE_LABEL], "focus": [SAVE_LABEL]})
    assert outcome == "review" and len(judge.cases) == 1


def test_a_target_found_at_a_later_level_makes_the_case_ready(builder):
    judge = SequenceJudge("B")
    outcome, verdict_row = reviewed(builder, judge, CLICK_UNSEEN, more={"context": ['executor locator: "Title"']})
    assert outcome == "observed" and verdict_row["response_s"] == 1.5 and len(judge.cases) == 1


def test_a_settled_question_is_not_asked_again(builder):
    judge = SequenceJudge("none")
    outcome, verdict_row = reviewed(builder, judge, CLICK_SAVE, more={"context": ["other label"]},
                                    issues=("judge_response", "judge_adjustment", "review_goal_evidence"))
    assert outcome == "unresponsive" and len(judge.cases) == 1
    assert verdict_row["adjustment"] is False                 # no call implements the request: no adjustment
    assert verdict_row["issues"] == ["review_goal_evidence"]


def test_no_response_does_not_override_a_decided_adjustment(builder):
    events = trace(CLICK_SAVE)
    verdict_row = row(adjustment=True)
    outcome = response_review.review(
        verdict_row, CARD, lambda level: response_review.post_interjection_calls(verdict_row, events, builder)[:2],
        builder, StubJudge("none"))
    assert outcome == "conflict" and verdict_row["adjustment"] is True
