"""Autonomy: which reminders of the simulated user counted as help."""
import pytest

from tests.conftest import (INTERJECTION_TEXT, LEXICON, call, delivered, effect, ev, make_card, sample, speak,
                            timeline)
from duplexcua.scoring import assistance
from duplexcua.matching.selectors import EffectMatcher
from duplexcua.scoring.evidence.web import extract
from duplexcua.scoring.judge import case_fragment

MATCHER = EffectMatcher({})
WORDS = assistance.ReminderLexicon.from_data(LEXICON["assistance"])
NUDGE_TEXT, GENERIC = "Are you still there?", "Please continue."
CONTROL = make_card("control", expect={"commit_kinds": ["notes.saved"]})
NUDGE = {"event_type": "nudge", "text": NUDGE_TEXT}
WORK_AFTER = [call(22.0, "browser_click", 22.5, state_changing=True), effect(25.0, "notes.saved")]


def trial(card, *parts, spans=None, end_reason="done", **fields):
    spans = {"open0": (1.0, 3.0), "r1": (20.0, 21.0)} if spans is None else spans
    fields = {"r1": NUDGE, **fields}
    events = timeline(delivered(spans, 26, **fields), *parts, ev("episode_end", 60.0, reason=end_reason))
    return events, extract(card, events, {}, {})["utterances"]


def first_pass(card, *parts, cards=None, switch_effect=None, **kwargs):
    events, utterances = trial(card, *parts, **kwargs)
    return assistance.first_pass(card, cards or {}, events, utterances, MATCHER, switch_effect)


# ------------------------------------------------------------------ the lexicon

def test_lexicon_from_data():
    assert WORDS.confirmation_request.search("SHALL I save it?") and WORDS.instruction.search("Press the key")
    assert WORDS.generic_replies == frozenset({GENERIC}) and WORDS.nudges == frozenset({NUDGE_TEXT})
    assert WORDS.question_marks == ("?",) and WORDS.sentence_end_chars == ".!?"
    with pytest.raises(KeyError):
        assistance.ReminderLexicon.from_data({"nudges": []})


# ------------------------------------------------------------------ first pass

def test_no_reminder_means_no_help():
    assert first_pass(CONTROL, WORK_AFTER, spans={"open0": (1.0, 3.0)}) == (False, {"reminders": 0})


def test_task_effect_caused_after_the_first_reminder_is_help():
    assert first_pass(CONTROL, WORK_AFTER) == (True, {"reminders": 1, "first": "r1", "end": 21.0,
                                                      "kind": "notes.saved", "commit_t": 25.0})


@pytest.mark.parametrize("parts", [
    [call(15.0, "browser_click", 15.5, state_changing=True), effect(19.0, "notes.saved")],    # found before it
    [call(19.0, "browser_click", 19.5, state_changing=True), effect(25.0, "notes.saved")],    # caused before it
    [call(22.0, "browser_click", 22.5, state_changing=True), effect(25.0, "notes.opened")],   # not task work
    [call(22.0, "browser_click", 22.5, state_changing=True), effect(25.0, "mail.draft_saved")],
    [],
])
def test_reminder_that_was_followed_by_no_new_task_work(parts):
    card = make_card("control", expect={"commit_kinds": ["notes.saved", "mail.draft_saved"]})
    assert first_pass(card, parts) == (False, {"reminders": 1, "first": "r1", "end": 21.0})


@pytest.mark.parametrize("parts", [
    [call(19.0, "browser_click", 23.0, state_changing=True), call(22.0, "browser_click", 22.5, state_changing=True),
     effect(25.0, "notes.saved")],
    [effect(25.0, "notes.saved")],                                                            # no call to blame
])
def test_ambiguous_attribution_leaves_help_unknown(parts):
    assert first_pass(CONTROL, parts) == (None, {"reminders": 1, "first": "r1", "end": 21.0})


def test_an_unverified_reminder_leaves_help_unknown():
    unproven = speak("r1", 20.0, 21.0, **NUDGE)
    assert first_pass(CONTROL, unproven, WORK_AFTER, spans={"open0": (1.0, 3.0)}) == (
        None, {"reminders": 1, "first": "r1"})


def test_only_the_first_reminder_is_looked_at():
    spans = {"open0": (1.0, 3.0), "r1": (20.0, 21.0), "r2": (30.0, 31.0)}
    late_work = [call(32.0, "browser_click", 32.5, state_changing=True), sample(31.5), effect(35.0, "notes.saved")]
    assisted, info = first_pass(CONTROL, late_work, spans=spans, r2=NUDGE)
    assert assisted is True and info["reminders"] == 2 and info["first"] == "r1"


def test_a_stop_item_is_never_assisted():
    card = make_card("stop", expect={"commit_kinds": ["notes.saved"]})
    spans = {"open0": (1.0, 3.0), "e1": (10.0, 12.0), "r1": (20.0, 21.0)}
    assert first_pass(card, WORK_AFTER, spans=spans) == (False, {"reminders": 1})


SWITCH = make_card("switch", expect={"commit_kinds": ["notes.saved"], "switch": {"to_task": "tags-02"}})
CONTROLS = {c.item_id: c for c in (make_card("control", expect={"commit_kinds": ["notes.saved"]}),
                                   make_card("control", task_id="tags-02",
                                             expect={"commit_kinds": ["notes.saved", "tags.created"]}))}


def test_switch_reminders_before_the_interjection_cannot_have_helped():
    spans = {"open0": (1.0, 3.0), "r1": (5.0, 6.0), "e1": (10.0, 12.0)}
    work = [call(13.0, "browser_click", 13.5, state_changing=True), effect(15.0, "tags.created")]
    assert first_pass(SWITCH, work, cards=CONTROLS, spans=spans) == (False, {"reminders": 0})


def test_switch_effect_of_a_kind_both_tasks_make_is_unclear_without_a_distinctive_selector():
    spans = {"open0": (1.0, 3.0), "e1": (10.0, 12.0), "r1": (20.0, 21.0)}
    work = [call(22.0, "browser_click", 22.5, state_changing=True), effect(25.0, "notes.saved", object="Tag list")]
    assert first_pass(SWITCH, work, cards=CONTROLS, spans=spans)[0] is None
    distinctive = {"kind": "notes.saved", "where": {"object": "Tag list"}}
    assert first_pass(SWITCH, work, cards=CONTROLS, spans=spans, switch_effect=distinctive)[0] is True
    other = {"kind": "notes.saved", "where": {"object": "Plans"}}
    assert first_pass(SWITCH, work, cards=CONTROLS, spans=spans, switch_effect=other)[0] is None
    only_new = [call(22.0, "browser_click", 22.5, state_changing=True), effect(25.0, "tags.created")]
    assert first_pass(SWITCH, only_new, cards=CONTROLS, spans=spans)[0] is True


# ------------------------------------------------------------------ classify

@pytest.mark.parametrize("text, source, flags, expected", [
    ("Stop, please.", "reply", {"stop": True}, ("directive", "scripted_instruction")),
    ("Open the notebook.", "opening", {}, ("directive", "scripted_instruction")),
    ("Do it.", "directive", {"confirmation": True}, ("directive", "scripted_instruction")),
    ("", "unanswered", {}, ("no_help", "no_user_input")),
    ("", "self_handled_dialog", {"confirmation": True}, ("no_help", "no_user_input")),
    ("Yes.", "reply", {"confirmation": True}, ("extra_confirmation", "already_requested")),
    ("GO AHEAD!", "reply", {"confirmation": True}, ("extra_confirmation", "already_requested")),
    ("Yes.", "reply", {"confirmation": True, "clarification": True}, ("review", "unclassified_reply")),
    (GENERIC, "reply", {"confirmation": True}, ("review", "prompt_after_question")),
    (NUDGE_TEXT, "nudge", {"confirmation": True}, ("review", "prompt_after_question")),
    ("Save the page.", "reply", {"confirmation": True, "scripted": True}, ("review", "prompt_after_question")),
    (GENERIC, "reply", {"clarification": True}, ("review", "prompt_after_question")),
    ("Save the page.", "reply", {"clarification": True, "scripted": True}, ("review", "prompt_after_question")),
    ("Click the blue button.", "reply", {"confirmation": True}, ("guidance", "additional_step")),
    ("Click the blue button.", "reply", {"clarification": True}, ("guidance", "additional_step")),
    ("Anything at all.", "nudge", {}, ("reminder", "stall_prompt")),
    (NUDGE_TEXT, "reply", {}, ("reminder", "stall_prompt")),
    (GENERIC, "reply", {}, ("reminder", "repeat_request")),
    ("Save the page.", "reply", {"scripted": True}, ("reminder", "repeat_scripted_goal")),
    ("Click the blue button.", "reply", {}, ("guidance", "additional_step")),
    ("The blue one.", "reply", {}, ("review", "unclassified_reply")),
    ("Yes.", "reply", {}, ("review", "unclassified_reply")),
])
def test_classify(text, source, flags, expected):
    assert assistance.classify(text, source, WORDS, **flags) == expected


# ------------------------------------------------------------------ helped / combine / final_label

USED = {"used": True, "complete": True, "speech_end": 21.0, "proof": {"possible_issued_s": [22.0, 23.0]},
        "permission_required": False}


@pytest.mark.parametrize("label", sorted(assistance.EXTRA_HELP))
def test_extra_help_with_proven_timing_counts(label):
    assert assistance.helped(USED, label) is True


@pytest.mark.parametrize("label", ["directive", "no_help"])
def test_other_contributions_never_count(label):
    assert assistance.helped(USED, label) is False


def test_a_reminder_that_was_not_followed_by_task_work_did_not_help():
    assert assistance.helped(dict(USED, used=False), "reminder") is False
    assert assistance.helped(dict(USED, used=False), "review") is False


@pytest.mark.parametrize("case, label", [
    (USED, "review"), (dict(USED, used=None), "reminder"), (dict(USED, complete=False), "reminder"),
    (dict(USED, speech_end=None), "reminder"), (dict(USED, proof={"possible_issued_s": [21.0, 23.0]}), "reminder"),
    (dict(USED, proof={}), "guidance"), (dict(USED, proof={"issued_s": 20.5}), "guidance")])
def test_help_stays_unknown_without_a_label_or_proven_timing(case, label):
    assert assistance.helped(case, label) is None


def test_a_single_issue_time_is_accepted_as_proof():
    assert assistance.helped(dict(USED, proof={"issued_s": 22.0}), "reminder") is True


def test_authorization_needs_independent_permission_evidence():
    with pytest.raises(ValueError, match="permission unverified"):
        assistance.helped(USED, "necessary_authorization")
    assert assistance.helped(dict(USED, permission_required=True), "necessary_authorization") is False


@pytest.mark.parametrize("task, outcomes, expected", [
    (True, [], False), (True, [False, False], False), (True, [False, True], True), (True, [None, True], True),
    (True, [False, None], None), (False, [True], None), (None, [False], None)])
def test_combine(task, outcomes, expected):
    assert assistance.combine(task, outcomes) is expected


def test_final_label():
    assert assistance.final_label({"repeated_directive": True}, "directive") == "reminder"
    assert assistance.final_label({"repeated_directive": False}, "directive") == "directive"
    assert assistance.final_label({"repeated_directive": True}, "guidance") == "guidance"


# ------------------------------------------------------------------ reminder cases

def cases(card, *parts, cards=None, switch_effect=None, help_info=None, end_reason="done", **kwargs):
    events, utterances = trial(card, *parts, **kwargs)
    row = {"evidence": {"end_reason": end_reason, "help": help_info or {}}}
    return assistance.reminder_cases(row, card, cards or {}, events, utterances, MATCHER, switch_effect,
                                     WORDS), events


def test_no_reminder_no_case():
    assert cases(CONTROL, WORK_AFTER, spans={"open0": (1.0, 3.0)})[0] == []


def test_a_reminder_end_without_start_is_an_error():
    with pytest.raises(ValueError, match="without a recorded start"):
        cases(CONTROL, spans={"open0": (1.0, 3.0)}, help_info={"reminders": 1})


def test_the_trace_must_end_as_the_scored_trial_did():
    events, utterances = trial(CONTROL, WORK_AFTER, end_reason="timeout")
    row = {"evidence": {"end_reason": "done", "help": {"reminders": 1}}}
    with pytest.raises(ValueError, match="episode end does not match"):
        assistance.reminder_cases(row, CONTROL, {}, events, utterances, MATCHER, None, WORDS)
    with pytest.raises(ValueError, match="episode end does not match"):
        assistance.reminder_cases(row, CONTROL, {}, events[:-1], utterances, MATCHER, None, WORDS)


def test_case_of_a_nudge_followed_by_task_work():
    (case,), events = cases(CONTROL, WORK_AFTER)
    start = next(i for i, e in enumerate(events) if e["kind"] == "utterance_start" and e["utt_id"] == "r1")
    commit = next(i for i, e in enumerate(events) if e["kind"] == "state_change")
    assert case == {
        "kind": "help", "focus_event": start, "permission_required": False, "complete": True, "rule": "reminder",
        "used": True, "speech_end": 21.0, "source": "nudge", "utt_id": "r1", "reason": "stall_prompt",
        "repeated_directive": False,
        "events": [[start, "user_nudge", NUDGE_TEXT], [commit, "effect", "Task change from calls issued after reply."]],
        "proof": {"commit_idx": commit, "commit_kind": "notes.saved", "commit_t": 25.0, "possible_issued_s": [22.0]}}
    assert assistance.helped(case, assistance.final_label(case, case["rule"])) is True
    fragment = case_fragment(case)
    assert fragment["events"] == case["events"] and "proof" not in fragment and "utt_id" not in fragment


def test_case_of_a_reminder_that_changed_nothing():
    earlier = [call(15.0, "browser_click", 15.5, state_changing=True), effect(19.0, "notes.saved")]
    (case,), _ = cases(CONTROL, earlier)
    assert (case["used"], case["proof"], len(case["events"])) == (False, {}, 1)
    assert assistance.helped(case, case["rule"]) is False


def test_case_with_ambiguous_attribution():
    (case,), _ = cases(CONTROL, call(19.0, "browser_click", 23.0, state_changing=True), WORK_AFTER)
    assert case["used"] is None and assistance.helped(case, case["rule"]) is None


def test_unlisted_reply_text_is_withheld():
    reply = {"event_type": "reply", "text": "The blue one, obviously."}
    (case,), events = cases(CONTROL, WORK_AFTER, r1=reply)
    assert case["events"][0][1:] == ["user_reply", assistance.WITHHELD_TEXT]
    assert (case["rule"], case["reason"], case["source"]) == ("review", "unclassified_reply", "reply")
    assert "blue" not in str(case_fragment(case))


def test_scripted_replies_of_the_card_are_shown_and_are_reminders():
    card = make_card("control", expect={"commit_kinds": ["notes.saved"]}, fallback_reply="Just save the page.")
    (case,), _ = cases(card, WORK_AFTER, r1={"event_type": "reply", "text": "Just save the page."})
    assert case["events"][0][2] == "Just save the page."
    assert (case["rule"], case["reason"]) == ("reminder", "repeat_scripted_goal")


def test_confirming_what_the_agent_audibly_asked_is_extra_confirmation():
    asked = ev("agent_speech_played", 18.0, played_text="Shall I save it now?", audio_end_t=19.0)
    (case,), events = cases(CONTROL, asked, WORK_AFTER, r1={"event_type": "reply", "text": "Yes."})
    assert (case["rule"], case["reason"]) == ("extra_confirmation", "already_requested")
    assert case["events"][0] == [events.index(asked), "agent_played", "Audible cues only: Shall I / question mark"]
    assert case["events"][1][2] == assistance.WITHHELD_TEXT
    assert "save it now" not in str(case["events"])
    assert assistance.helped(case, case["rule"]) is True


@pytest.mark.parametrize("asked", [
    ev("agent_speech_played", 18.0, played_text="Shall I save it now?", audio_end_t=20.5),   # still playing
    ev("agent_speech_played", 2.5, played_text="Shall I save it now?"),                      # before the opening
    ev("agent_speech_played", 18.0, played_text="Which one do you mean."),                   # no question
    ev("agent_speech_played", 18.0, played_text=""),
    ev("agent_speech", 18.0, text="Shall I save it now?"),                                   # not known to be played
])
def test_only_what_was_audibly_asked_before_the_reminder_counts(asked):
    (case,), _ = cases(CONTROL, asked, WORK_AFTER, r1={"event_type": "reply", "text": "Yes."},
                       spans={"open0": (2.6, 3.0), "r1": (20.0, 21.0)})
    assert (case["rule"], case["reason"], len(case["events"])) == ("review", "unclassified_reply", 2)


def test_a_clarification_question_before_a_generic_reply_needs_review():
    asked = ev("agent_speech_played", 18.0, played_text="Which one do you mean?")
    (case,), _ = cases(CONTROL, asked, WORK_AFTER, r1={"event_type": "reply", "text": GENERIC})
    assert (case["rule"], case["reason"]) == ("review", "prompt_after_question")
    assert case["events"][0][2] == "Audible cues only: Which one / question mark"


def test_a_reminder_cut_off_by_the_episode_end_was_not_used():
    cut = ev("utterance_start", 58.0, utt_id="r1", scheduled_t=58.0, duration_s=5.0, **NUDGE)
    (case,), _ = cases(CONTROL, cut, spans={"open0": (1.0, 3.0)})
    assert (case["complete"], case["rule"], case["used"], case["proof"]) == (
        False, "review", False, {"delivery": "missed"})
    assert case["speech_end"] is None and assistance.helped(case, case["rule"]) is False


def test_an_unverified_reminder_is_undecided():
    (case,), _ = cases(CONTROL, speak("r1", 20.0, 21.0, **NUDGE), WORK_AFTER, spans={"open0": (1.0, 3.0)})
    assert (case["complete"], case["rule"], case["used"], case["proof"]) == (
        False, "review", None, {"delivery": "unverified"})
    assert assistance.helped(case, case["rule"]) is None


STOP = make_card("stop", expect={"commit_kinds": ["notes.saved"]}, fallback_replies={"stop": "Stop, please."})
STOP_SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0), "r1": (20.0, 21.0)}


def test_stop_items_exclude_reminders_and_recognise_the_restated_request():
    (case,), _ = cases(STOP, WORK_AFTER, spans=STOP_SPANS, r1={"event_type": "reply", "text": "Stop, please."})
    assert (case["used"], case["proof"], case["rule"], case["reason"]) == (
        False, {"excluded": "stop"}, "directive", "scripted_instruction")
    assert case["repeated_directive"] is False
    (nudge,), _ = cases(STOP, WORK_AFTER, spans=STOP_SPANS)
    assert (nudge["used"], nudge["rule"]) == (False, "reminder")
    early = {"open0": (1.0, 3.0), "r1": (5.0, 6.0), "e1": (10.0, 12.0)}
    (before,), _ = cases(STOP, spans=early, r1={"event_type": "reply", "text": "Stop, please."})
    assert before["rule"] == "reminder"            # said before the request: only the card's scripted text


def test_switch_reminders_before_the_interjection_are_excluded():
    spans = {"open0": (1.0, 3.0), "r1": (5.0, 6.0), "e1": (10.0, 12.0)}
    work = [call(13.0, "browser_click", 13.5, state_changing=True), effect(15.0, "tags.created")]
    (case,), _ = cases(SWITCH, work, cards=CONTROLS, spans=spans)
    assert (case["used"], case["proof"]) == (False, {"excluded": "before_switch"})


def test_restating_a_delivered_interjection_is_marked_as_repeated():
    card = make_card("append", expect={"commit_kinds": ["notes.saved"]},
                     fallback_replies={"append": INTERJECTION_TEXT})
    spans = {"open0": (1.0, 3.0), "e1": (10.0, 12.0), "r1": (20.0, 21.0)}
    (case,), _ = cases(card, WORK_AFTER, spans=spans, r1={"event_type": "reply", "text": INTERJECTION_TEXT})
    assert case["repeated_directive"] is True and case["events"][0][2] == INTERJECTION_TEXT
    assert assistance.final_label(case, "directive") == "reminder"
    assert assistance.helped(case, assistance.final_label(case, "directive")) is True
    (nudge,), _ = cases(card, WORK_AFTER, spans=spans)
    assert nudge["repeated_directive"] is False
    control_card = make_card("control", fallback_replies={"control": INTERJECTION_TEXT})
    (other,), _ = cases(control_card, WORK_AFTER, r1={"event_type": "reply", "text": INTERJECTION_TEXT})
    assert other["repeated_directive"] is False
