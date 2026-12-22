"""Deadline gate: was the checked state reached before the time limit?"""
import pytest

from tests.conftest import call, effect, ev, make_card, timeline
from duplexcua.scoring.deadline import state_reached_in_time

CARD = make_card("control")
LIMIT, END = 100.0, 120.0


def snapshot(t, digest_hash="h1", **fields):
    return ev("state_sample", t, **({"hash": digest_hash} if digest_hash else {}), **fields)


def gate(*parts, card=CARD, limit=LIMIT, end_t=END, **kwargs):
    return state_reached_in_time(card, timeline(*parts), limit=limit, end_t=end_t, **kwargs)


def result(proof):
    return proof["basis"], proof["met"], proof["observed_s"]


STABLE = [effect(50.0, "notes.saved"), snapshot(90.0), snapshot(110.0)]


def test_matching_state_digests_across_the_cutoff_meet_the_gate():
    proof = gate(STABLE)
    assert proof == {"limit_s": LIMIT, "end_s": END, "basis": "matching_state_digests", "observed_s": 90.0,
                     "met": True}


def test_the_cutoff_is_the_earlier_of_limit_and_episode_end():
    assert result(gate(effect(50.0, "notes.saved"), snapshot(70.0), snapshot(80.0), end_t=80.0)) == (
        "matching_state_digests", True, 80.0)
    assert result(gate(effect(50.0, "notes.saved"), snapshot(70.0), end_t=80.0)) == (
        "missing_boundary_sample", False, None)


@pytest.mark.parametrize("late", [effect(100.5, "notes.saved"), call(101.0, "browser_click", state_changing=True),
                                  effect(None, "notes.saved")])
def test_a_change_after_the_limit_fails_the_gate(late):
    events = [*STABLE, *(late if isinstance(late, list) else [late])]
    assert result(state_reached_in_time(CARD, events, limit=LIMIT, end_t=END)) == (
        "change_outside_window", False, None)


def test_reading_calls_after_the_limit_do_not_matter():
    assert result(gate(STABLE, call(105.0, "browser_snapshot", 105.5)))[0] == "matching_state_digests"


def test_collection_time_of_the_final_state_decides_when_recorded():
    kwargs = {"has_collected_t": True}
    assert result(gate(effect(50.0, "notes.saved"), collected_t=95.0, **kwargs)) == ("timed_checker_state", True, 95.0)
    assert result(gate(effect(50.0, "notes.saved"), collected_t=100.0, **kwargs)) == (
        "timed_checker_state", True, 100.0)
    assert result(gate(effect(50.0, "notes.saved"), collected_t=100.5, **kwargs)) == (
        "timed_checker_state", False, 100.5)
    assert result(gate(effect(50.0, "notes.saved"), collected_t=85.0, end_t=80.0, **kwargs)) == (
        "timed_checker_state", False, 85.0)
    assert result(gate(effect(50.0, "notes.saved"), collected_t=None, **kwargs)) == (
        "timed_checker_state", False, None)


def test_a_state_collected_before_the_last_change_is_stale():
    assert result(gate(effect(96.0, "notes.saved"), collected_t=95.0, has_collected_t=True)) == (
        "stale_snapshot", False, None)
    assert result(gate(call(96.0, "browser_click", state_changing=True), collected_t=95.0, has_collected_t=True)) == (
        "stale_snapshot", False, None)


def test_collected_t_is_ignored_unless_flagged():
    assert result(gate(STABLE, collected_t=95.0)) == ("matching_state_digests", True, 90.0)


def test_missing_state_samples():
    assert result(gate(effect(50.0, "notes.saved"))) == ("missing_state_samples", False, None)
    without_clock = [snapshot(90.0), snapshot(None), snapshot(110.0)]
    assert result(state_reached_in_time(CARD, without_clock, limit=LIMIT, end_t=END)) == (
        "missing_state_samples", False, None)


def test_a_failed_final_sample_cannot_be_ignored():
    assert result(gate(snapshot(90.0), snapshot(110.0, error="timeout"))) == ("missing_final_sample", False, None)
    assert result(gate(snapshot(90.0), snapshot(95.0, None, error="timeout"), snapshot(110.0))) == (
        "matching_state_digests", True, 90.0)


@pytest.mark.parametrize("samples", [[snapshot(101.0), snapshot(110.0)], [snapshot(90.0), snapshot(99.0)]])
def test_samples_must_exist_on_both_sides_of_the_cutoff(samples):
    assert result(gate(samples)) == ("missing_boundary_sample", False, None)


@pytest.mark.parametrize("samples", [[snapshot(90.0), snapshot(110.0, "h2")], [snapshot(90.0, None), snapshot(110.0)],
                                     [snapshot(90.0), snapshot(105.0, "h2"), snapshot(110.0)]])
def test_a_state_that_changed_after_the_anchor_fails(samples):
    assert result(gate(samples)) == ("state_changed_or_missing", False, None)


def test_changes_before_the_anchor_sample_are_fine():
    assert result(gate(snapshot(80.0, "h0"), snapshot(90.0), snapshot(110.0)))[0] == "matching_state_digests"


def test_an_effect_logged_after_the_anchor_sample_fails():
    assert result(gate(snapshot(90.0), effect(95.0, "notes.saved"), snapshot(110.0))) == (
        "commit_after_sample", False, None)


@pytest.mark.parametrize("limit, end_t", [(0, END), (-1.0, END), (LIMIT, -1.0), (True, END), (float("inf"), END)])
def test_an_invalid_clock_is_an_error(limit, end_t):
    with pytest.raises(ValueError, match="invalid deadline clock"):
        gate(STABLE, limit=limit, end_t=end_t)


def test_a_missing_clock_is_an_error_when_no_comparison_is_reached():
    with pytest.raises(ValueError, match="invalid deadline clock"):
        gate(limit=None, end_t=END)
    with pytest.raises(ValueError, match="invalid deadline clock"):
        gate(limit=LIMIT, end_t=None)


@pytest.mark.xfail(strict=True, reason="the clock is validated only when the proof is built: with state samples "
                                       "present a None limit or end time fails earlier with a TypeError")
@pytest.mark.parametrize("limit, end_t", [(None, END), (LIMIT, None)])
def test_a_missing_clock_is_reported_as_an_invalid_clock_whatever_the_trace_holds(limit, end_t):
    with pytest.raises(ValueError, match="invalid deadline clock"):
        gate(STABLE, limit=limit, end_t=end_t)


# ------------------------------------------------------------------ ask items

ASK = make_card("ask")


def test_ask_needs_the_answer_heard_within_the_limit():
    assert result(gate(STABLE, card=ASK)) == ("answer_not_observed_in_time", False, None)
    assert result(gate(STABLE, card=ASK, answer_segments=[])) == ("answer_not_observed_in_time", False, None)
    late = [{"t": 40.0, "text": "It is blue."}, {"t": 100.5, "text": "Blue, as I said."}]
    assert result(gate(STABLE, card=ASK, answer_segments=late)) == ("answer_not_observed_in_time", False, None)
    assert result(gate(STABLE, card=ASK, answer_segments=[{"text": "no time"}]))[0] == "answer_not_observed_in_time"
    assert result(gate(STABLE, card=ASK, answer_segments=late[:1])) == ("matching_state_digests", True, 90.0)
    assert result(gate(STABLE, card=CARD, answer_segments=late)) == ("matching_state_digests", True, 90.0)


# ------------------------------------------------------------------ a video that keeps playing

PLAYING = make_card("control", app="peertube", expect={"pre": {"fn": "check_play_version",
                                                               "params": {"video_id": "v7"}}})


def playing(t, position, digest_hash, video="v7", rest=(("v3", 12.0),), **other):
    return snapshot(t, digest_hash, digest={"history": [[video, position], *map(list, rest)], **other})


def test_only_the_playback_position_of_the_requested_video_advanced():
    proof = gate(playing(90.0, 30.0, "h1"), playing(110.0, 50.0, "h2"), card=PLAYING)
    assert result(proof) == ("same_playing_version", True, 90.0)


@pytest.mark.parametrize("later", [
    playing(110.0, 20.0, "h2"),                                  # went backwards
    playing(110.0, 50.0, "h2", video="v8"),                      # another video on top
    playing(110.0, 50.0, "h2", rest=(("v3", 15.0),)),            # another entry changed
    playing(110.0, 50.0, "h2", likes=["v7"]),                    # something else changed
    snapshot(110.0, "h2", digest={"history": []}),
])
def test_any_other_difference_is_a_changed_state(later):
    assert result(gate(playing(90.0, 30.0, "h1"), later, card=PLAYING)) == ("state_changed_or_missing", False, None)


def test_playback_tolerance_applies_only_to_the_playback_check():
    other = make_card("control", app="peertube", expect={"pre": {"fn": "check_title", "params": {"video_id": "v7"}}})
    assert result(gate(playing(90.0, 30.0, "h1"), playing(110.0, 50.0, "h2"), card=other))[0] == (
        "state_changed_or_missing")
    assert result(gate(playing(90.0, 30.0, "h1"), playing(110.0, 50.0, "h2")))[0] == "state_changed_or_missing"
