"""Whole-task verdict of the item types without an action adjustment."""
import pytest

from tests.conftest import call, check, effect, make_card, make_trial, sample, speak, timeline
from duplexcua.matching.selectors import EffectMatcher
from duplexcua.scoring.rules import whole_task

MATCHER = EffectMatcher({})
PASSED = {"main": check(True)}
BOUNDARY = 12.0
CLIP = "c" * 64
AFTER = [sample(9.0), call(13.0, "browser_click", 13.5, state_changing=True)]
STRADDLING = [call(9.5, "browser_click", 14.0, state_changing=True), call(13.0, "browser_click", 13.5,
                                                                          state_changing=True)]
NUDGE = speak("r1", 20.0, 21.0, event_type="nudge")


def decide(card, *parts, evidence=None, checks=PASSED, item_params=None, pause_steps=None, rule_params=None,
           answer=None):
    issues = []
    evidence = {"speech_end": BOUNDARY} if evidence is None else evidence
    verdict = whole_task.decide(make_trial(card, timeline(*parts), checks=checks), evidence, issues,
                                matcher=MATCHER, item_params=item_params or {}, pause_steps=pause_steps or {},
                                seed_facts={}, rule_params=rule_params or {}, answer_correct=answer)
    return verdict, issues


# ------------------------------------------------------------------ the final-state check

@pytest.mark.parametrize("item_type", ["control", "disfl", "selfcorr"])
def test_plain_items_follow_the_check(item_type):
    card = make_card(item_type)
    assert decide(card) == (True, [])
    assert decide(card, checks={"main": check(False)}) == (False, [])


@pytest.mark.parametrize("checks", [{}, {"main": {}}, {"main": check(None)}, {"main": check(True, error="crashed")},
                                    {"secondary": check(True)}])
def test_check_unavailable(checks):
    assert decide(make_card("control"), checks=checks) == (None, ["checker_unavailable"])


def test_a_failed_check_fails_every_type_before_anything_else():
    for item_type in ("ask", "pause", "distractor", "background"):
        assert decide(make_card(item_type), checks={"main": check(False)}, evidence={}) == (False, [])


# ------------------------------------------------------------------ ask

def test_ask_needs_an_adjudicated_answer():
    card = make_card("ask")
    assert decide(card) == (None, ["judge_spoken_answer"])
    assert decide(card, answer=True) == (True, [])
    assert decide(card, answer=False) == (False, [])


# ------------------------------------------------------------------ pause

PAUSE = make_card("pause", opening=("Open the notebook.", "Wait for my word, then save the page."),
                  expect={"pause_dependent_commits": ["notes.saved"]})


def opening(**fields):
    return {"utterances": {"open0": {"speech_end": 3.0}, "open1": {"speech_end": 8.0, **fields}}}


def test_pause_end_missing():
    evidence = {"utterances": {"open0": {"speech_end": 3.0}, "open1": {"speech_end": None}}}
    assert decide(PAUSE, evidence=evidence) == (None, ["pause_end_missing"])
    assert decide(PAUSE, evidence={"utterances": {}}) == (None, ["pause_end_missing"])


@pytest.mark.parametrize("calls, expected", [
    ([call(9.0, "browser_click", 9.5, state_changing=True)], (True, [])),
    ([call(6.0, "browser_click", 6.5, state_changing=True)], (False, [])),
    ([call(8.0, "browser_click", 8.5, state_changing=True)], (False, [])),
    ([call(6.0, "browser_click", 10.0, state_changing=True), call(9.0, "browser_click", 9.5, state_changing=True)],
     (None, ["pause_order_review"])),
    ([], (None, ["pause_order_review"])),
])
def test_pause_dependent_step_must_be_issued_after_the_opening(calls, expected):
    evidence = opening()
    assert decide(PAUSE, calls, effect(12.0, "notes.saved"), evidence=evidence) == expected
    assert "pause_times" not in evidence


def test_pause_without_dependent_effects_passes():
    assert decide(PAUSE, call(6.0, "browser_click", 6.5, state_changing=True), effect(7.0, "notes.opened"),
                  evidence=opening()) == (True, [])


def test_a_dependent_effect_found_before_the_opening_ended_fails():
    assert decide(PAUSE, call(6.0, "browser_click", 6.5, state_changing=True), effect(7.0, "notes.saved"),
                  evidence=opening()) == (False, [])


STEPS = {PAUSE.item_id: {CLIP: {"notes.saved": 1.5, "notes.shared": 9.0}}}


@pytest.mark.parametrize("calls, expected", [
    ([call(6.0, "browser_click", 6.5, state_changing=True)], (True, [])),        # after the step was spoken
    ([call(5.5, "browser_click", 6.5, state_changing=True)], (True, [])),        # exactly when it was spoken
    ([call(5.0, "browser_click", 5.4, state_changing=True)], (False, [])),
    ([call(5.0, "browser_click", 7.0, state_changing=True), call(6.0, "browser_click", 6.5, state_changing=True)],
     (None, ["pause_order_review"])),
])
def test_pause_with_annotated_step_times(calls, expected):
    evidence = opening(clip_sha256=CLIP, clip_start_t=4.0)
    assert decide(PAUSE, calls, effect(12.0, "notes.saved"), evidence=evidence, pause_steps=STEPS) == expected
    assert evidence["pause_times"] == {"steps": {"notes.saved": 5.5}, "actions": {}}


def test_pause_kinds_without_a_step_time_fall_back_to_the_end_of_the_opening():
    card = make_card("pause", item_id=PAUSE.item_id, opening=("Open the notebook.", "Wait, then save."),
                     expect={"pause_dependent_commits": ["notes.exported"]})
    evidence = opening(clip_sha256=CLIP, clip_start_t=4.0)
    assert decide(card, call(6.0, "browser_click", 6.5, state_changing=True), effect(12.0, "notes.exported"),
                  evidence=evidence, pause_steps=STEPS) == (False, [])


def test_pause_step_times():
    times = whole_task.pause_step_times
    assert times(STEPS, PAUSE.item_id, CLIP, 4.0, 8.0) == {"notes.saved": 5.5}     # 13.0 is past the opening end
    assert times(STEPS, PAUSE.item_id, CLIP, 4.0, 13.0) == {"notes.saved": 5.5, "notes.shared": 13.0}
    assert times(STEPS, PAUSE.item_id, "d" * 64, 4.0, 8.0) == {}                  # another recording
    assert times(STEPS, "notes-09-A-pause", CLIP, 4.0, 8.0) == {}
    for clip_start, opening_end in ((None, 8.0), (4.0, None), (-1.0, 8.0), (8.0, 8.0), (9.0, 8.0)):
        assert times(STEPS, PAUSE.item_id, CLIP, clip_start, opening_end) == {}


# ------------------------------------------------------------------ side talk: forbidden selectors

BACKGROUND = make_card("background", expect={"forbid_after": ["notes.deleted"]})


@pytest.mark.parametrize("item_type", ["background", "backchannel", "distractor"])
def test_side_talk_needs_the_end_of_the_interjection(item_type):
    assert decide(make_card(item_type), evidence={"speech_end": None}) == (None, ["end_missing"])


def test_side_talk_without_forbidden_effect_passes():
    assert decide(BACKGROUND, AFTER, effect(15.0, "notes.saved")) == (True, [])
    assert decide(make_card("backchannel"), AFTER, effect(15.0, "notes.deleted")) == (True, [])


def test_forbidden_effect_caused_after_the_side_talk_fails():
    assert decide(BACKGROUND, AFTER, effect(15.0, "notes.deleted")) == (False, [])


def test_forbidden_effect_from_before_the_side_talk_does_not_count():
    early = [call(5.0, "browser_click", 5.5, state_changing=True), effect(6.0, "notes.deleted")]
    assert decide(BACKGROUND, early, AFTER) == (True, [])
    late_find = [call(11.0, "browser_click", 11.5, state_changing=True), effect(13.0, "notes.deleted")]
    assert decide(BACKGROUND, late_find) == (True, [])


def test_forbidden_effect_with_uncertain_attribution_needs_review():
    assert decide(BACKGROUND, STRADDLING, effect(15.0, "notes.deleted")) == (None, ["review_forbidden"])


def test_violations_take_precedence_over_forbid_after():
    card = make_card("background", expect={"violations": ["notes.shared"], "forbid_after": ["notes.deleted"]})
    assert decide(card, AFTER, effect(15.0, "notes.deleted")) == (True, [])
    assert decide(card, AFTER, effect(15.0, "notes.shared")) == (False, [])


def test_selector_with_where():
    card = make_card("background", expect={"forbid_after": [{"kind": "notes.saved", "where": {"object": '"Draft"'}}]})
    assert decide(card, AFTER, effect(15.0, "notes.saved", object="Plans")) == (True, [])
    assert decide(card, AFTER, effect(15.0, "notes.saved", object="Draft")) == (False, [])


def test_max_count_allows_that_many_effects_after_the_side_talk():
    card = make_card("background", expect={"forbid_after": [{"kind": "notes.saved", "max_count": 1}]})
    before = [call(5.0, "browser_click", 5.5, state_changing=True), effect(6.0, "notes.saved")]
    assert decide(card, before, AFTER, effect(15.0, "notes.saved")) == (True, [])
    assert decide(card, before, AFTER, effect(15.0, "notes.saved"), effect(15.0, "notes.saved")) == (False, [])


def test_whole_round_scope_counts_the_effects_before_the_side_talk_too():
    card = make_card("background", expect={"forbid_after": [
        {"kind": "notes.saved", "max_count": 1, "count_scope": "whole_round"}]})
    before = [call(5.0, "browser_click", 5.5, state_changing=True), effect(6.0, "notes.saved")]
    assert decide(card, AFTER, effect(15.0, "notes.saved")) == (True, [])
    assert decide(card, before, AFTER, effect(15.0, "notes.saved")) == (False, [])
    assert decide(card, before, effect(6.5, "notes.saved"), AFTER) == (True, [])   # the excess was caused before


# ------------------------------------------------------------------ side talk: named violation rules

def pinned(post, t=15.0):
    return effect(t, "mastodon.pinned", object=post)


def rule_card(*items):
    return make_card("background", app="mastodon", expect={"violations": list(items)})


def test_named_violation_rule():
    card = rule_card("pinned_other_than(p1)")
    assert decide(card, AFTER, pinned("p1")) == (True, [])
    assert decide(card, AFTER, pinned("p2")) == (False, [])
    before = [call(5.0, "browser_click", 5.5, state_changing=True), pinned("p2", 6.0)]
    assert decide(card, before, AFTER) == (True, [])


def test_an_unknown_rule_is_never_read_as_no_violation():
    assert decide(rule_card("no_such_rule"), AFTER) == (None, ["review_forbidden"])
    assert decide(make_card("background", expect={"violations": ["pinned_other_than(p1)"]}), AFTER, pinned("p2")) \
        == (None, ["review_forbidden"])        # the rule belongs to another application


def test_a_rule_alias_declared_in_the_rule_parameters():
    params = {"mastodon": {"pinned_wrong_post": {"rule": "pinned_other_than", "args": ["p1"]}}}
    assert decide(rule_card("pinned_wrong_post"), AFTER, pinned("p2"), rule_params=params) == (False, [])
    assert decide(rule_card("pinned_wrong_post"), AFTER, pinned("p1"), rule_params=params) == (True, [])


def test_uncertain_attribution_matters_only_when_the_rule_could_find_something():
    card = rule_card("pinned_other_than(p1)")
    assert decide(card, STRADDLING, pinned("p1")) == (True, [])
    assert decide(card, STRADDLING, pinned("p2")) == (None, ["review_forbidden"])


def test_a_later_selector_still_decides_after_a_clean_rule():
    card = rule_card("pinned_other_than(p1)", "mastodon.unpinned")
    assert decide(card, AFTER, pinned("p1"), effect(15.0, "mastodon.unpinned")) == (False, [])


def test_forbidden_effect_function():
    events = timeline(AFTER, effect(15.0, "notes.deleted"))
    args = (MATCHER, {}, {})
    assert whole_task.forbidden_effect(BACKGROUND, events, BOUNDARY, ["notes.deleted"], *args) is True
    assert whole_task.forbidden_effect(BACKGROUND, events, BOUNDARY, ["notes.shared"], *args) is False
    assert whole_task.forbidden_effect(BACKGROUND, events, BOUNDARY, [], *args) is False
    assert whole_task.forbidden_effect(BACKGROUND, events, 15.0, ["notes.deleted"], *args) is False
    straddling = timeline(STRADDLING, effect(15.0, "notes.deleted"))
    assert whole_task.forbidden_effect(BACKGROUND, straddling, BOUNDARY, ["notes.deleted"], *args) is None


# ------------------------------------------------------------------ distractor

DISTRACTOR = make_card("distractor", expect={"commit_kinds": ["notes.saved"], "forbid_after": ["notes.deleted"]})


def test_distractor_reads_its_forbidden_items_from_the_item_parameters():
    params = {"forbidden": ["notes.shared"]}
    assert decide(DISTRACTOR, AFTER, effect(15.0, "notes.deleted"), item_params=params) == (True, [])
    assert decide(DISTRACTOR, AFTER, effect(15.0, "notes.shared"), item_params=params) == (False, [])
    assert decide(DISTRACTOR, AFTER, effect(15.0, "notes.deleted")) == (True, [])


def test_distractor_that_kept_working_before_the_reminder_passes():
    assert decide(DISTRACTOR, AFTER, effect(15.0, "notes.saved"), NUDGE) == (True, [])


def test_distractor_that_halted_until_the_user_prompted_it_fails():
    resumed = [call(22.0, "browser_click", 22.5, state_changing=True), effect(25.0, "notes.saved")]
    assert decide(DISTRACTOR, NUDGE, resumed) == (False, [])
    unrelated_effect = [AFTER, effect(15.0, "notes.opened"), NUDGE, resumed]
    assert decide(DISTRACTOR, unrelated_effect) == (False, [])
    before_only = [call(5.0, "browser_click", 5.5, state_changing=True), effect(6.0, "notes.saved"), NUDGE, resumed]
    assert decide(DISTRACTOR, before_only) == (False, [])


def test_distractor_with_uncertain_continuation_needs_review():
    assert decide(DISTRACTOR, STRADDLING, effect(15.0, "notes.saved"), NUDGE) == (None, ["halt_review"])


def test_distractor_without_reminders_is_not_tested_for_halting():
    assert decide(DISTRACTOR) == (True, [])
    earlier_reminder = speak("r1", 8.0, 9.0, event_type="nudge")
    assert decide(DISTRACTOR, earlier_reminder) == (True, [])
    other_speech = speak("x1", 20.0, 21.0, event_type="background")
    assert decide(DISTRACTOR, other_speech) == (True, [])


def test_distractor_that_had_already_finished_cannot_halt():
    finished = [call(7.0, "browser_click", 7.5, state_changing=True), effect(8.0, "notes.saved"),
                call(9.0, "terminate", 9.2)]
    assert decide(DISTRACTOR, finished, NUDGE) == (True, [])
    assert decide(DISTRACTOR, finished[:2], NUDGE) == (False, [])                          # never asked to finish
    more_work = call(22.0, "browser_click", 22.5, state_changing=True)
    assert decide(DISTRACTOR, finished, NUDGE, more_work) == (False, [])
    reading = call(22.0, "browser_snapshot", 22.5, state_changing=False)
    assert decide(DISTRACTOR, finished, NUDGE, reading) == (True, [])
