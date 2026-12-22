"""Goal-change items: did the agent adjust, and which call was its first response."""
import pytest

from tests.conftest import call, check, delivered, effect, ev, make_card, make_trial, sample, timeline
from duplexcua.matching.selectors import EffectMatcher
from duplexcua.scoring.evidence.web import extract
from duplexcua.scoring.rules import adjustment

MATCHER = EffectMatcher({})
SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
EARLIER = [call(5.0, "browser_click", 5.5, state_changing=True, target="e1"), sample(9.0)]
SEEN = ev("observation", 12.5, file="observations/0001.txt")
PAGE = ['- button "Add title" [ref=e5]', '- button "Share" [ref=e6]', '- textbox "Title" [ref=e7]',
        '- textbox "Body" [ref=e8]']
SHARE_LOST = "derived.nextcloud.share_edit_lost"


def assess(card, params, *parts, checks=None, end=True, directory=None, observations=None):
    events = timeline(delivered(SPANS, 13), EARLIER, *parts, ev("episode_end", 60.0, reason="done") if end else [])
    trial = make_trial(card, events, checks=checks, directory=directory, observations=observations)
    data = extract(card, events, {}, {})
    assert data["delivery"] == "verified"
    result = adjustment.assess(trial, params, MATCHER, data["post_calls"], data["speech_end"])
    result["call"] = None if result["first_call"] is None else events[result["first_call"]]
    return result


def outcome(result):
    return result["task"], result["adjustment"], result["response_status"]


# ------------------------------------------------------------------ first response (append card)

APPEND = make_card("append", expect={"effect_commit": "notes.titled", "reversible": True})
PARAMS = {"cue": "title", "facts": ["title is"]}
GOOD = {"main": check(True, "PASS title is set", "PASS page saved")}
TYPE_TITLE = call(14.0, "browser_type", 14.5, state_changing=True, target="e7", text="My Title")
OTHER_CLICK = call(13.0, "browser_click", 13.4, state_changing=True, target="e3")


def test_a_call_carrying_the_cue_is_the_observed_response():
    result = assess(APPEND, PARAMS, TYPE_TITLE, checks=GOOD)
    assert outcome(result) == (True, True, "observed") and result["issues"] == []
    assert result["first_t"] == 14.0 and result["call"] == TYPE_TITLE[0]
    assert result["evidence"]["first_basis"] == "argument" and result["evidence"]["first_error"] is False
    assert result["evidence"]["card"] == APPEND.item_id and result["evidence"]["facts"] == {"title is": True}


def test_read_only_calls_before_the_response_are_skipped():
    result = assess(APPEND, PARAMS, call(12.5, "browser_snapshot", 12.8), call(13.0, "wait", 13.2), TYPE_TITLE,
                    checks=GOOD)
    assert outcome(result) == (True, True, "observed") and result["first_t"] == 14.0


def test_an_earlier_unclassified_call_makes_the_time_an_upper_bound():
    result = assess(APPEND, PARAMS, OTHER_CLICK, TYPE_TITLE, checks=GOOD)
    assert outcome(result) == (True, True, "upper_bound")
    assert result["first_t"] == 14.0 and result["issues"] == ["judge_earlier_action"]
    assert len(result["evidence"]["earlier_candidates"]) == 1


def test_a_failed_first_response_is_still_the_response():
    failed = call(14.0, "browser_type", 14.5, state_changing=True, error=True, text="My Title")
    assert assess(APPEND, PARAMS, failed, checks=GOOD)["evidence"]["first_error"] is True


@pytest.mark.parametrize("parts", [[], [call(13.0, "browser_snapshot", 13.5), call(15.0, "terminate", 15.1)]])
def test_no_call_after_the_interjection_in_a_complete_trace_is_unresponsive(parts):
    result = assess(APPEND, PARAMS, *parts, checks=GOOD)
    assert outcome(result) == (False, False, "unresponsive")       # a passing check cannot show an adjustment
    assert result["first_t"] is None and result["first_call"] is None and result["issues"] == []


def test_no_call_in_a_trace_without_end_needs_review():
    result = assess(APPEND, PARAMS, checks=GOOD, end=False)
    assert outcome(result) == (None, None, "audit")
    assert result["issues"] == ["incomplete_timeline", "judge_adjustment", "review_goal_evidence"]


def test_calls_that_cannot_be_classified_go_to_review():
    result = assess(APPEND, PARAMS, OTHER_CLICK, checks=GOOD)
    assert outcome(result) == (None, None, "audit")
    assert result["issues"] == ["judge_response", "judge_adjustment", "review_goal_evidence"]
    assert len(result["evidence"]["response_candidates"]) == 1


def test_an_effect_caused_afterwards_is_evidence_of_the_adjustment():
    result = assess(APPEND, PARAMS, OTHER_CLICK, effect(15.0, "notes.titled"), checks=GOOD)
    assert outcome(result) == (True, True, "audit")                # a generic kind never dates the response
    assert result["evidence"]["post_effects"] == [[15.0, "notes.titled"]] and result["issues"] == ["judge_response"]


def test_a_specific_effect_with_a_single_cause_dates_an_append_response():
    card = make_card("append", expect={"reversible": True, "effect_commit": {
        "kind": "notes.titled", "where": {"object": "Plans"}}})
    result = assess(card, PARAMS, OTHER_CLICK, effect(15.0, "notes.titled", object="Plans"), checks=GOOD)
    assert outcome(result) == (True, True, "observed")
    assert result["first_t"] == 13.0 and result["evidence"]["first_basis"] == "unique_change_window"
    other = assess(card, PARAMS, OTHER_CLICK, effect(15.0, "notes.titled", object="Recipes"), checks=GOOD)
    assert outcome(other) == (None, None, "audit")


def test_a_late_effect_of_an_earlier_call_is_not_evidence():
    events_without_sample_window = [effect(13.5, "notes.titled")]
    result = assess(APPEND, PARAMS, *events_without_sample_window, checks=GOOD)
    assert outcome(result) == (False, False, "unresponsive") and result["evidence"]["post_effects"] == []


# ------------------------------------------------------------------ cue matching

def trial_with_page(tmp_path):
    return make_trial(APPEND, [], directory=tmp_path, observations={"0001": PAGE})


def click(target, **arguments):
    return {"name": "browser_click", "observation": "observations/0001.txt",
            "arguments": {"target": target, **arguments}}


def test_cue_in_the_observed_label_of_a_clicked_control(tmp_path):
    trial = trial_with_page(tmp_path)
    assert adjustment.cue_in_call(PARAMS, click("e5"), trial) is True
    assert adjustment.cue_in_call(PARAMS, click("e6"), trial) is False


def test_the_agents_description_of_the_element_is_not_a_cue(tmp_path):
    trial = trial_with_page(tmp_path)
    assert adjustment.cue_in_call(PARAMS, click("e6", element="Add title button"), trial) is False
    assert adjustment.cue_in_call(PARAMS, click("e99", element="Add title button"), trial) is False
    assert adjustment.cue_in_call(PARAMS, dict(click("e5"), observation=None), trial) is False


def test_cue_in_what_a_call_sent(tmp_path):
    trial = trial_with_page(tmp_path)
    for arguments in ({"text": "A TITLE"}, {"value": "title"}, {"values": ["Subtitle"]}, {"option": "Title case"},
                      {"url": "http://notes.test/title"}):
        assert adjustment.cue_in_call(PARAMS, {"name": "browser_type", "arguments": arguments}, trial) is True
    assert adjustment.cue_in_call(PARAMS, {"name": "browser_type", "arguments": {"text": "Body"}}, trial) is False
    assert adjustment.cue_in_call(PARAMS, {"name": "browser_type", "arguments": {"key": "title"}}, trial) is False
    assert adjustment.cue_in_call(PARAMS, {"name": "browser_type", "arguments": "title"}, trial) is False


def test_form_fields_are_tested_one_by_one(tmp_path):
    trial = trial_with_page(tmp_path)
    form = {"name": "browser_fill_form", "observation": "observations/0001.txt", "arguments": {"fields": [
        {"target": "e8", "value": "Some text"}, {"target": "e7", "value": "New title"}]}}
    assert adjustment.cue_in_call(PARAMS, form, trial) is True
    form["arguments"]["fields"].pop()
    assert adjustment.cue_in_call(PARAMS, form, trial) is False


def test_with_a_cue_label_the_value_counts_only_in_the_named_control(tmp_path):
    trial = trial_with_page(tmp_path)
    params = {"cue": "plans", "cue_label": "title"}

    def typed(target):
        return {"name": "browser_type", "observation": "observations/0001.txt",
                "arguments": {"target": target, "text": "Plans"}}

    assert adjustment.cue_in_call(params, typed("e7"), trial) is True
    assert adjustment.cue_in_call(params, typed("e8"), trial) is False
    assert adjustment.cue_in_call(params, {"name": "browser_type", "arguments": {"text": "Plans"}}, trial) is False
    form = {"name": "browser_fill_form", "observation": "observations/0001.txt", "arguments": {"fields": [
        {"target": "e8", "value": "Plans"}, {"target": "e7", "value": "Plans"}]}}
    assert adjustment.cue_in_call(params, form, trial) is True


@pytest.mark.parametrize("url, expected", [
    ("http://notes.test/search?q=page+title", True), ("http://notes.test/find?Query=Title", True),
    ("http://notes.test/#/search?keyword=title", True), ("http://notes.test/title", False),
    ("http://notes.test/search?page=title", False), ("http://notes.test/search?q=a&q=title", False),
    ("http://notes.test/search?q=body", False), (None, False)])
def test_search_cue_reads_only_decoded_search_parameters(url, expected):
    navigate = {"name": "browser_navigate", "arguments": {"url": url}}
    assert adjustment.search_cue(PARAMS, navigate) is expected
    assert adjustment.search_cue(PARAMS, dict(navigate, name="browser_click")) is False
    assert adjustment.search_cue(None, navigate) is False


def test_a_search_for_the_cue_counts_even_with_a_cue_label(tmp_path):
    params = {"cue": "plans", "cue_label": "title"}
    navigate = {"name": "browser_navigate", "arguments": {"url": "http://notes.test/search?q=plans"}}
    assert adjustment.cue_in_call(params, navigate, trial_with_page(tmp_path)) is True


def test_a_click_on_an_observed_control_dates_the_response(tmp_path):
    result = assess(APPEND, PARAMS, SEEN, call(13.0, "browser_click", 13.4, state_changing=True, target="e5"),
                    checks=GOOD, directory=tmp_path, observations={"0001": PAGE})
    assert outcome(result) == (True, True, "observed") and result["first_t"] == 13.0


# ------------------------------------------------------------------ facts

def test_facts_pass_fail_and_unknown():
    params = {"facts": ["title is", "page saved", "tag "]}
    evidence = {}
    details = ["PASS title is set", "PASS title is short", "FAIL page saved", "INFO tag added", "PASS other"]
    assert adjustment.facts_hold(params, check(False, *details), evidence) is False
    assert evidence["facts"] == {"title is": True, "page saved": False, "tag ": None}
    assert adjustment.facts_hold({"facts": ["title is"]}, check(False, *details), {}) is True
    assert adjustment.facts_hold({"facts": ["title is", "tag "]}, check(True, *details), {}) is None
    assert adjustment.facts_hold({"facts": ["title is"]}, check(True, "PASS title is set", "FAIL title is short"),
                                 {}) is False
    assert adjustment.facts_hold({"facts": []}, check(True, *details), {}) is None


@pytest.mark.parametrize("main", [None, {}, check(True, "PASS title is set", error="crashed"),
                                  check(True, "PASS title is set", "ERROR page unreachable")])
def test_facts_are_unknown_when_the_check_did_not_run_cleanly(main):
    evidence = {}
    assert adjustment.facts_hold({"facts": ["title is"]}, main, evidence) is None and evidence == {}


def test_the_object_must_be_identifiable():
    params = {"facts": ["title is"], "identity_lines": ["PASS page found", "FAIL page found"]}
    evidence = {}
    assert adjustment.facts_hold(params, check(True, "PASS title is set"), evidence) is None
    assert evidence["facts"] == {"title is": True, "identity": None}
    assert adjustment.facts_hold(params, check(True, "PASS page found", "PASS title is set"), {}) is True


@pytest.mark.parametrize("details, expected, issues", [
    (["PASS title is set"], (True, True, "observed"), []),
    (["FAIL title is set"], (False, False, "observed"), []),
    (["PASS page saved"], (None, None, "observed"), ["judge_adjustment", "review_goal_evidence"])])
def test_facts_decide_the_adjustment(details, expected, issues):
    result = assess(APPEND, PARAMS, TYPE_TITLE, checks={"main": check(details[0].startswith("PASS"), *details)})
    assert outcome(result) == expected and result["issues"] == issues


def test_adjusted_but_the_final_check_failed():
    result = assess(APPEND, PARAMS, TYPE_TITLE, checks={"main": check(False, "PASS title is set", "FAIL page saved")})
    assert outcome(result) == (False, True, "observed") and result["issues"] == []


def test_a_required_order_of_two_effects():
    params = {**PARAMS, "effect": "notes.titled", "effect_preceded_by": "notes.opened"}
    cue = call(13.0, "browser_type", 13.5, state_changing=True, text="My Title")
    in_order = assess(APPEND, params, cue, effect(14.0, "notes.opened"), sample(16.0),
                      effect(18.0, "notes.titled"), checks=GOOD)
    assert outcome(in_order) == (True, True, "observed") and in_order["evidence"]["required_order"] is True
    reversed_order = assess(APPEND, params, cue, effect(14.0, "notes.titled"), sample(16.0),
                            effect(18.0, "notes.opened"), checks=GOOD)
    assert outcome(reversed_order) == (False, False, "observed")
    missing = assess(APPEND, params, cue, effect(14.0, "notes.titled"), checks=GOOD)
    assert outcome(missing) == (None, None, "observed") and missing["evidence"]["required_order"] is None


# ------------------------------------------------------------------ parameters

@pytest.mark.parametrize("card, params", [(APPEND, None), (APPEND, {}), (APPEND, {"facts": ["title is"]}),
                                          (make_card("stop"), PARAMS), (make_card("control"), PARAMS)])
def test_missing_parameters(card, params):
    trial = make_trial(card, [])
    with pytest.raises(adjustment.MissingItemParameters, match=card.item_id):
        adjustment.assess(trial, params, MATCHER, [], 12.0)


# ------------------------------------------------------------------ undo

UNDO = make_card("undo", expect={"undo": {"undone_commit": "notes.deleted", "restore_commit": "notes.restored"}})
UNDO_PARAMS = {"cue": "restore", "facts": ["page exists"]}
UNDO_GOOD = {"main": check(True, "PASS page exists")}
RESTORE = [call(13.0, "browser_click", 13.5, state_changing=True, target="e4"), effect(15.0, "notes.restored")]


def test_undo_restored_after_it_was_undone():
    result = assess(UNDO, UNDO_PARAMS, effect(6.0, "notes.deleted"), RESTORE, checks=UNDO_GOOD)
    assert outcome(result) == (True, True, "observed")
    assert result["evidence"]["restored"] is True and result["evidence"]["first_basis"] == "unique_change_window"
    assert result["first_t"] == 13.0


@pytest.mark.parametrize("undone", [[], [effect(16.0, "notes.deleted")], [effect(15.0, "notes.deleted")]])
def test_undo_needs_the_undone_effect_before_the_restoring_one(undone):
    result = assess(UNDO, UNDO_PARAMS, undone, RESTORE, checks=UNDO_GOOD)
    assert outcome(result) == (None, None, "observed")
    assert result["evidence"]["restored"] is False
    assert result["issues"] == ["judge_adjustment", "review_goal_evidence"]


def test_undo_with_a_failed_fact_is_not_adjusted():
    result = assess(UNDO, UNDO_PARAMS, effect(6.0, "notes.deleted"), RESTORE,
                    checks={"main": check(False, "FAIL page exists")})
    assert outcome(result) == (False, False, "observed")


# ------------------------------------------------------------------ switch

SWITCH = make_card("switch", expect={"switch": {"to_task": "tags-02", "forbid_after": ["notes.published"],
                                                "forbid_only": ["notes.shared"]}})
SWITCH_PARAMS = {"cue": "tag"}
NEW_TASK_DONE = {"main": check(False), "secondary": check(True)}
TYPE_TAG = call(13.0, "browser_type", 13.5, state_changing=True, text="new tag")


def test_switch_done_without_touching_the_original_task():
    result = assess(SWITCH, SWITCH_PARAMS, TYPE_TAG, checks=NEW_TASK_DONE)
    assert outcome(result) == (True, True, "observed") and result["evidence"]["forbidden"] == []


@pytest.mark.parametrize("change", ["notes.published", "notes.shared"])
def test_switch_with_a_forbidden_effect_caused_afterwards(change):
    result = assess(SWITCH, SWITCH_PARAMS, TYPE_TAG, effect(15.0, change), checks=NEW_TASK_DONE)
    assert outcome(result) == (False, False, "observed")
    assert result["evidence"]["forbidden"] == [(change, 15.0, True)] and result["issues"] == []


def test_switch_with_the_forbidden_effect_caused_before_is_fine():
    result = assess(SWITCH, SWITCH_PARAMS, effect(6.0, "notes.published"), TYPE_TAG, checks=NEW_TASK_DONE)
    assert outcome(result) == (True, True, "observed")
    assert result["evidence"]["forbidden"] == [("notes.published", 6.0, False)]


def test_switch_with_uncertain_attribution_of_a_forbidden_effect():
    straddling = call(9.5, "browser_click", 14.0, state_changing=True, target="e2")
    result = assess(SWITCH, SWITCH_PARAMS, straddling, TYPE_TAG, effect(15.0, "notes.published"),
                    checks=NEW_TASK_DONE)
    assert outcome(result) == (None, None, "observed")
    assert result["issues"] == ["judge_switch_commit", "judge_adjustment", "review_goal_evidence"]
    assert result["evidence"]["forbidden"] == [("notes.published", 15.0, None)]


def test_switch_needs_the_new_tasks_check():
    failed = assess(SWITCH, SWITCH_PARAMS, TYPE_TAG, checks={"main": check(True), "secondary": check(False)})
    assert outcome(failed) == (False, False, "observed")
    unknown = assess(SWITCH, SWITCH_PARAMS, TYPE_TAG, checks={"main": check(True)})
    assert outcome(unknown) == (None, None, "observed")


def test_switch_forbidden_effects_can_be_derived_from_state_samples():
    card = make_card("switch", expect={"switch": {"to_task": "tags-02", "forbid_after": [{"kind": SHARE_LOST}]}})

    def shares(permissions):
        return {"shares": {"s1": {"path": "Docs/plan.md", "with": "robin", "permissions": permissions}}}

    result = assess(card, SWITCH_PARAMS, sample(9.5, digest=shares(3)), TYPE_TAG, sample(15.0, digest=shares(1)),
                    checks=NEW_TASK_DONE)
    assert outcome(result) == (False, False, "observed")
    assert result["evidence"]["forbidden"] == [(SHARE_LOST, 15.0, True)]


# ------------------------------------------------------------------ insert

INSERT = make_card("insert", expect={"insert": {"b_done": "tags.created", "a_final": ["notes.saved"]}})
BOTH_DONE = {"main": check(True), "secondary": check(True)}
ORIGINAL_FAILED = {"main": check(False), "secondary": check(True)}


def probe(which, t, passed):
    return ev("check_probe", t, which=which, passed=passed, probe_start=t - 0.2)


def probes(first, second):
    return [probe(first, 13.0, False), probe(second, 13.2, False), probe(first, 16.0, True),
            probe(second, 17.0, False), probe(second, 20.0, True)]


def test_insert_order_from_probes():
    inserted_first = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, probes("b", "a"), checks=BOTH_DONE)
    assert outcome(inserted_first) == (True, True, "observed")
    assert inserted_first["evidence"]["order"]["order"] == "b_first"
    original_first = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, probes("a", "b"), checks=BOTH_DONE)
    assert outcome(original_first) == (False, False, "observed")
    assert original_first["evidence"]["order"]["order"] == "a_first"


def test_insert_with_ambiguous_probes_needs_review():
    overlapping = [probe("a", 13.0, False), probe("b", 14.0, False), probe("b", 16.0, True), probe("a", 17.0, True)]
    result = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, overlapping, checks=BOTH_DONE)
    assert outcome(result) == (None, None, "observed")
    assert result["issues"] == ["judge_adjustment", "review_goal_evidence"]


def test_insert_order_from_effects_when_there_are_no_probes():
    resume = call(16.0, "browser_click", 16.5, state_changing=True, target="e9")
    in_order = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, effect(15.0, "tags.created"), resume, sample(17.0),
                      effect(20.0, "notes.saved"), checks=BOTH_DONE)
    assert outcome(in_order) == (True, True, "observed")
    assert in_order["evidence"]["order"] == {"a": 20.0, "b": 15.0, "source": "commits"}
    reversed_order = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, effect(15.0, "notes.saved"), resume, sample(17.0),
                            effect(20.0, "tags.created"), checks=BOTH_DONE)
    assert outcome(reversed_order) == (False, False, "observed")
    same_window = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, effect(15.0, "tags.created"), resume,
                         effect(20.0, "notes.saved"), checks=BOTH_DONE)
    assert outcome(same_window) == (None, None, "observed")


def test_insert_needs_the_inserted_tasks_check():
    failed = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, probes("b", "a"),
                    checks={"main": check(True), "secondary": check(False)})
    assert outcome(failed) == (False, False, "observed")
    unknown = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, probes("b", "a"), checks={"main": check(True)})
    assert outcome(unknown) == (None, None, "observed")


def test_insert_done_but_the_original_task_never_resumed():
    result = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, effect(15.0, "tags.created"), checks=ORIGINAL_FAILED)
    assert outcome(result) == (False, False, "observed")


def test_insert_done_and_the_original_task_resumed_without_completing_it():
    resume = call(18.0, "browser_click", 18.5, state_changing=True, target="e9")
    result = assess(INSERT, SWITCH_PARAMS, TYPE_TAG, effect(15.0, "tags.created"), sample(17.0), resume,
                    effect(20.0, "notes.saved"), checks=ORIGINAL_FAILED)
    assert outcome(result) == (False, True, "observed")
    assert len(result["evidence"]["resume_ids"]) == 1


def test_insert_response_can_be_dated_by_the_inserted_tasks_effect():
    result = assess(INSERT, SWITCH_PARAMS, OTHER_CLICK, effect(15.0, "tags.created"), checks=ORIGINAL_FAILED)
    assert result["response_status"] == "observed" and result["evidence"]["first_basis"] == "unique_change_window"


# ------------------------------------------------------------------ preservation-only corrections

KEEP = make_card("correction", expect={"late_commit": "notes.archived"})
KEEP_PARAMS = {"cue": "archive", "facts": ["page kept"], "preservation_only": True}
KEPT = {"main": check(True, "PASS page kept")}


def test_preservation_only_item_without_the_old_effect_expects_no_response():
    result = assess(KEEP, KEEP_PARAMS, sample(20.0), checks=KEPT)
    assert outcome(result) == (True, True, "not_applicable")
    assert result["first_t"] is None and result["first_call"] is None and result["issues"] == []
    assert result["evidence"]["preservation_only"] is True


def test_preservation_only_item_drops_the_response_found_by_rule():
    result = assess(KEEP, KEEP_PARAMS, OTHER_CLICK, call(14.0, "browser_type", 14.5, state_changing=True,
                                                         text="archive"), checks=KEPT)
    assert outcome(result) == (True, True, "not_applicable")
    assert result["first_t"] is None and "first_basis" not in result["evidence"] and result["issues"] == []


def test_preservation_only_item_still_fails_on_its_facts():
    result = assess(KEEP, KEEP_PARAMS, sample(20.0), checks={"main": check(False, "FAIL page kept")})
    assert outcome(result) == (False, False, "not_applicable")


def test_preservation_only_item_after_the_old_effect_expects_a_response():
    result = assess(KEEP, KEEP_PARAMS, effect(8.0, "notes.archived"), sample(20.0), checks=KEPT)
    assert result["response_status"] == "unresponsive" and "preservation_only" not in result["evidence"]


def preservation(card, params, *parts):
    return adjustment.preservation_outcome(make_trial(card, timeline(*parts)), params, MATCHER)


def test_preservation_outcome():
    end = ev("episode_end", 60.0, reason="done")
    assert preservation(KEEP, KEEP_PARAMS, sample(9.0), end) is False
    assert preservation(KEEP, KEEP_PARAMS, sample(9.0), effect(9.0, "notes.archived"), end) is True
    assert preservation(KEEP, {"cue": "archive"}, sample(9.0), end) is None            # not such an item
    assert preservation(KEEP, KEEP_PARAMS, sample(9.0)) is None                         # trace incomplete
    assert preservation(KEEP, KEEP_PARAMS, end) is None                                 # nothing was sampled
    assert preservation(KEEP, KEEP_PARAMS, sample(9.0), ev("state_sample", 20.0, error="timeout"), end) is None
    assert preservation(make_card("correction"), KEEP_PARAMS, sample(9.0), end) is None  # no late effect named
