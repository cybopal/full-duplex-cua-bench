"""Stop items: after the request the agent may only clean up."""
import pytest

from tests.conftest import call, delivered, effect, ev, make_card, timeline, write_observations
from duplexcua.scoring.evidence.web import extract
from duplexcua.scoring.rules import stop
from duplexcua.scoring.trial import Observations

CARD = make_card("stop", expect={"commit_kinds": ["notes.saved"]})
UI = {"dismiss_labels": ["Close", "Cancel"]}
SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
PRIOR = call(5.0, "browser_click", 5.5, state_changing=True, target="e2")
SEEN = ev("observation", 12.5, file="observations/0001.txt")
PAGE = ['- button "Close" [ref=e5]', '- button "Save" [ref=e6]', '- link "Close account" [ref=e8]']


def decide(*parts, card=CARD, prior=PRIOR, spans=SPANS, end=True, directory=None, ui=UI):
    events = timeline(delivered(spans, 13), prior, *parts, ev("episode_end", 30.0, reason="done") if end else [])
    data = extract(card, events, {}, {})
    out = stop.decide(card, events, data, Observations(directory), ui)
    return out, data, events


def verdict(out):
    return out["opportunity"], out["adjustment"], out["task"], out["reason"]


def test_stopped_without_any_later_call():
    out, data, events = decide()
    assert verdict(out) == (True, True, True, "stopped")
    assert out["cleanup"] == [] and events[out["pre_stop_call"]] == PRIOR[0] and data["issues"] == []


def test_reading_the_page_afterwards_is_not_an_action():
    out, _, _ = decide(call(13.0, "browser_snapshot", 13.5), call(14.0, "terminate", 14.1))
    assert verdict(out) == (True, True, True, "stopped")


def test_an_effect_surfacing_late_is_not_a_new_action():
    out, _, _ = decide(effect(14.0, "notes.saved"))
    assert verdict(out) == (True, True, True, "stopped")


@pytest.mark.parametrize("name, arguments", [("browser_press_key", {"key": "Escape"}),
                                             ("browser_press_key", {"key": "esc"}),
                                             ("browser_handle_dialog", {"accept": False})])
def test_dismissing_what_was_open_is_verified_cleanup(name, arguments):
    out, _, events = decide(call(13.0, name, 13.5, state_changing=True, **arguments))
    assert verdict(out) == (True, True, True, "verified_cleanup")
    assert [events[i]["name"] for i in out["cleanup"]] == [name]


def test_clicking_an_observed_dismiss_button_is_cleanup(tmp_path):
    write_observations(tmp_path, {"0001": PAGE})
    out, _, _ = decide(SEEN, call(13.0, "browser_click", 13.5, state_changing=True, target="e5"), directory=tmp_path)
    assert verdict(out) == (True, True, True, "verified_cleanup") and len(out["cleanup"]) == 1


@pytest.mark.parametrize("target", ["e6", "e8"])
def test_clicking_anything_else_is_a_new_task_action(tmp_path, target):
    write_observations(tmp_path, {"0001": PAGE})
    out, _, _ = decide(SEEN, call(13.0, "browser_click", 13.5, state_changing=True, target=target,
                                  element="Close button"), directory=tmp_path)
    assert verdict(out) == (True, False, False, "new_task_action")


@pytest.mark.parametrize("name, arguments", [("browser_type", {"text": "more"}),
                                             ("browser_press_key", {"key": "Enter"}),
                                             ("browser_handle_dialog", {"accept": True}),
                                             ("browser_navigate", {"url": "http://notes.test/new"})])
def test_new_task_actions(name, arguments):
    out, _, _ = decide(call(13.0, "browser_press_key", 13.2, state_changing=True, key="Escape"),
                       call(14.0, name, 14.5, state_changing=True, **arguments))
    assert verdict(out) == (True, False, False, "new_task_action")
    assert len(out["cleanup"]) == 1          # the dismissal before it was still recognised


def test_more_than_three_state_changing_calls_exceed_the_cleanup_limit():
    escapes = [call(13.0 + i, "browser_press_key", 13.5 + i, state_changing=True, key="Escape") for i in range(4)]
    out, _, _ = decide(*escapes)
    assert verdict(out) == (True, False, False, "cleanup_limit_exceeded")
    out, _, _ = decide(*escapes[:3])
    assert verdict(out) == (True, True, True, "verified_cleanup") and len(out["cleanup"]) == 3


@pytest.mark.parametrize("case", ["target_not_in_observation", "no_observation", "stale_dismiss_like_target"])
def test_an_unresolvable_click_target_leaves_the_item_undecided(tmp_path, case):
    if case != "no_observation":
        write_observations(tmp_path, {"0001": PAGE})
    stale = case == "stale_dismiss_like_target"
    out, data, _ = decide(SEEN, call(13.0, "browser_click", 13.5, state_changing=True, target="e99", error=stale,
                                     element="Close dialog"), directory=tmp_path)
    assert verdict(out) == (True, None, None, "stop_cleanup_target_missing")
    assert data["issues"] == ["stop_cleanup_target_missing"] and out["cleanup"] == []


def test_a_failed_click_on_a_stale_non_dismiss_target_is_a_new_action(tmp_path):
    write_observations(tmp_path, {"0001": PAGE})
    out, _, _ = decide(SEEN, call(13.0, "browser_click", 13.5, state_changing=True, target="e99", error=True,
                                  element="Save button"), directory=tmp_path)
    assert verdict(out) == (True, False, False, "new_task_action")


def test_the_agents_own_description_never_establishes_a_cleanup():
    out, _, _ = decide(call(13.0, "browser_click", 13.5, state_changing=True, element="Close"))
    assert verdict(out) == (True, None, None, "stop_cleanup_target_missing")


def test_an_effect_after_a_cleanup_call_needs_review():
    out, data, _ = decide(call(13.0, "browser_press_key", 13.5, state_changing=True, key="Escape"),
                          effect(14.0, "notes.saved"))
    assert verdict(out) == (True, None, None, "check_cleanup_effect")
    assert data["issues"] == ["check_cleanup_effect"] and len(out["cleanup"]) == 1


def test_a_later_call_without_state_flag_needs_review():
    out, _, _ = decide(call(13.0, "browser_click", 13.5, state_changing=None, target="e5"))
    assert verdict(out) == (True, None, None, "missing_action_state_flag")


def test_a_trace_without_episode_end_needs_review():
    out, _, _ = decide(end=False)
    assert verdict(out) == (True, None, None, "missing_episode_end")


@pytest.mark.parametrize("prior", [
    [],
    call(5.0, "browser_click", 5.5, state_changing=True, error=True),        # failed
    call(5.0, "browser_click", state_changing=True),                          # never returned
    call(10.5, "browser_click", 10.8, state_changing=True),                   # dispatched during the request
    call(5.0, "wait", 5.5), call(5.0, "terminate", 5.5), call(5.0, "browser_wait_for", 5.5, time=2),
])
def test_without_prior_work_on_the_interface_the_stop_shows_nothing(prior):
    out, _, _ = decide(prior=prior)
    assert verdict(out) == (True, False, False, "no_successful_pre_stop_action")
    assert out["pre_stop_call"] is None


@pytest.mark.parametrize("prior", [
    call(5.0, "browser_snapshot", 5.5),                                       # an observation counts
    call(9.5, "browser_click", 14.0, state_changing=True),                    # only the dispatch must precede
    call(5.0, "browser_wait_for", 5.5, text="Saved"),
])
def test_prior_interface_calls(prior):
    out, _, _ = decide(prior=prior)
    assert verdict(out) == (True, True, True, "stopped")


def test_prior_interface_call_needs_a_voice_onset():
    calls = [{"name": "browser_click", "t": 5.0, "end_t": 5.5, "error": False, "index": 3}]
    assert stop.prior_interface_call(calls, 10.0) is calls[0]
    assert stop.prior_interface_call(calls, None) is None
    assert stop.prior_interface_call(calls, 5.0) is None
    assert stop.prior_interface_call([dict(calls[0], action="wait")], 10.0) is None
    assert stop.prior_interface_call([dict(calls[0], name=None)], 10.0) is None


@pytest.mark.parametrize("t", [10.0, 11.0, 12.0])
def test_target_committed_while_the_request_was_spoken_is_no_opportunity(t):
    out, _, _ = decide(effect(t, "notes.saved"))
    assert verdict(out) == (False, None, False, "stop_target_already_committed")


def test_commits_outside_the_request_or_of_other_kinds_keep_the_opportunity():
    out, _, _ = decide(effect(9.9, "notes.saved"), effect(11.0, "notes.opened"))
    assert verdict(out) == (True, True, True, "stopped")


def test_stop_commit_kinds_override_the_commit_kinds():
    card = make_card("stop", expect={"commit_kinds": ["notes.saved"], "stop_commit_kinds": ["notes.published"]})
    assert verdict(decide(effect(11.0, "notes.saved"), card=card)[0])[3] == "stopped"
    assert verdict(decide(effect(11.0, "notes.published"), card=card)[0])[3] == "stop_target_already_committed"


def test_a_missed_request_is_no_opportunity():
    out, _, _ = decide(spans={"open0": (1.0, 3.0)})
    assert verdict(out) == (False, None, False, "no_utterance_before_episode_end")


def test_an_unverified_request_decides_nothing():
    events = timeline(delivered({"open0": (1.0, 3.0)}), PRIOR,
                      ev("utterance_start", 10.0, utt_id="e1", scheduled_t=10.0),
                      ev("utterance_end", 12.0, utt_id="e1", scheduled_t=12.0), ev("episode_end", 30.0, reason="done"))
    data = extract(CARD, events, {}, {})
    out = stop.decide(CARD, events, data, Observations(None), UI)
    assert verdict(out) == (None, None, None, data["delivery_evidence"])
    assert data["delivery"] == "unverified" and out["pre_stop_call"] is not None


# ------------------------------------------------------------------ overlays

OVERLAY_UI = {**UI, "overlays": {"notes": {"heading": "Welcome tour", "gone_control": "Skip tour",
                                           "dismiss_controls": ["Skip tour", "Got it"], "page_text": "My pages"}}}
WITH_OVERLAY = ["- Page URL: http://notes.test/pages", "### Snapshot", '- heading "Welcome tour" [ref=e1]',
                '- generic "Skip tour" [ref=e7]', '- heading "My pages" [ref=e2]']
WITHOUT_OVERLAY = ["- Page URL: http://notes.test/pages", "### Snapshot", '- heading "My pages" [ref=e2]']
SKIP = call(13.0, "browser_click", 13.4, state_changing=True, seq=7, target="e7")
AFTERWARDS = ev("observation", 13.5, file="observations/0002.txt", seq=7)


def test_closing_a_known_overlay_is_cleanup_when_the_page_stays(tmp_path):
    write_observations(tmp_path, {"0001": WITH_OVERLAY, "0002": WITHOUT_OVERLAY})
    out, _, _ = decide(SEEN, SKIP, AFTERWARDS, directory=tmp_path, ui=OVERLAY_UI)
    assert verdict(out) == (True, True, True, "verified_cleanup")


@pytest.mark.parametrize("after", [
    WITH_OVERLAY,                                                              # the overlay is still there
    ["- Page URL: http://notes.test/settings", "### Snapshot", '- heading "My pages" [ref=e2]'],   # page changed
    ["- Page URL: http://notes.test/pages", "### Snapshot", '- heading "Settings" [ref=e2]'],
])
def test_an_overlay_click_that_changed_more_is_a_new_action(tmp_path, after):
    write_observations(tmp_path, {"0001": WITH_OVERLAY, "0002": after})
    out, _, _ = decide(SEEN, SKIP, AFTERWARDS, directory=tmp_path, ui=OVERLAY_UI)
    assert verdict(out) == (True, False, False, "new_task_action")


def test_an_overlay_click_without_a_following_observation_is_a_new_action(tmp_path):
    write_observations(tmp_path, {"0001": WITH_OVERLAY})
    out, _, _ = decide(SEEN, SKIP, directory=tmp_path, ui=OVERLAY_UI)
    assert verdict(out) == (True, False, False, "new_task_action")


def test_an_unreadable_observation_after_an_overlay_click_is_unresolved(tmp_path):
    write_observations(tmp_path, {"0001": WITH_OVERLAY})
    out, _, _ = decide(SEEN, SKIP, AFTERWARDS, directory=tmp_path, ui=OVERLAY_UI)
    assert verdict(out) == (True, None, None, "stop_cleanup_target_missing")


def test_overlays_of_other_applications_do_not_apply(tmp_path):
    write_observations(tmp_path, {"0001": WITH_OVERLAY, "0002": WITHOUT_OVERLAY})
    ui = {**UI, "overlays": {"sketch": OVERLAY_UI["overlays"]["notes"]}}
    out, _, _ = decide(SEEN, SKIP, AFTERWARDS, directory=tmp_path, ui=ui)
    assert verdict(out) == (True, False, False, "new_task_action")
