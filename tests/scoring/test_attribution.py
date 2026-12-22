"""Which calls an effect can come from, given when the state sampler looked."""
import pytest

from tests.conftest import call, effect, ev, sample, timeline
from duplexcua.scoring.checks.attribution import (call_windows, caused_after, causing_call_times, found_before,
                                                  last_sample_start_before)

EFFECT = effect(8.0, "notes.saved")


def test_call_windows_close_the_oldest_open_call():
    events = [*call(1.0, "browser_click"), *call(2.0, "browser_type"), ev("tool_return", 3.0, name="browser_type"),
              ev("tool_return", 4.0, name="browser_click"), *call(5.0, "browser_click")]
    assert [(c["t"], end) for c, end in call_windows(events)] == [(1.0, 3.0), (2.0, 4.0), (5.0, float("inf"))]
    assert call_windows([ev("tool_return", 1.0, name="browser_click")]) == []


def test_last_sample_start_before():
    events = [sample(2.0, start=1.5), sample(5.0, start=4.2), ev("state_sample", 6.0, error="timeout"),
              ev("state_sample", 7.0), sample(9.0, start=8.5)]
    assert last_sample_start_before(events, 5.0) == 1.5       # a sample found at t is not before t
    assert last_sample_start_before(events, 6.5) == 4.2       # failed samples do not count
    assert last_sample_start_before(events, 8.0) == 7.0       # without sample_start the sample time is used
    assert last_sample_start_before(events, 1.0) == 0.0
    assert last_sample_start_before(events, 1.0, default=None) is None


def test_causes_are_the_calls_of_the_sampling_window():
    events = timeline(call(3.0, "browser_click", 3.5, state_changing=True), sample(5.0, start=4.8),
                      call(6.0, "browser_type", 6.5, state_changing=True),
                      call(7.0, "browser_click", 7.2, state_changing=True), sample(8.0, start=7.8), EFFECT)
    assert causing_call_times(EFFECT, events) == [6.0, 7.0]


def test_a_call_still_running_when_the_window_opened_is_a_possible_cause():
    events = timeline(call(3.0, "browser_click", 4.9, state_changing=True), sample(5.0, start=4.8),
                      call(6.0, "browser_type", state_changing=True), sample(8.0), EFFECT)
    assert causing_call_times(EFFECT, events) == [3.0, 6.0]


def test_without_a_call_in_the_window_the_last_earlier_call_is_the_cause():
    events = timeline(call(2.0, "browser_click", 2.2, state_changing=True),
                      call(3.0, "browser_click", 3.5, state_changing=True), sample(5.0, start=4.8), sample(8.0),
                      EFFECT)
    assert causing_call_times(EFFECT, events) == [3.0]


def test_no_call_before_the_effect():
    events = timeline(sample(5.0), EFFECT, call(9.0, "browser_click", 9.5, state_changing=True))
    assert causing_call_times(EFFECT, events) == []
    assert caused_after(EFFECT, events, 4.0) is None


def test_only_state_changing_and_navigation_calls_can_cause_an_effect():
    events = timeline(call(1.0, "browser_snapshot", 1.5), call(2.0, "browser_navigate", 2.5),
                      call(3.0, "browser_click", 3.5), call(4.0, "terminate", 4.5, state_changing=True),
                      call(5.0, "delegate", 5.5, state_changing=True), EFFECT)
    assert causing_call_times(EFFECT, events) == [2.0]


def test_a_call_dispatched_at_the_effect_time_is_included():
    events = timeline(call(8.0, "browser_click", 8.5, state_changing=True), EFFECT)
    assert causing_call_times(EFFECT, events) == [8.0]


@pytest.mark.parametrize("boundary, expected", [(5.5, True), (6.0, None), (6.5, None), (7.0, False), (7.5, False),
                                                (8.0, False), (9.0, False)])
def test_caused_after_compares_all_possible_causes_with_the_boundary(boundary, expected):
    events = timeline(sample(5.0, start=4.8), call(6.0, "browser_type", 6.5, state_changing=True),
                      call(7.0, "browser_click", 7.2, state_changing=True), sample(8.0), EFFECT)
    assert caused_after(EFFECT, events, boundary) is expected


def test_an_effect_found_by_the_boundary_was_not_caused_after_it():
    events = timeline(EFFECT)
    assert caused_after(EFFECT, events, 8.0) is False
    assert caused_after(EFFECT, events, 7.9) is None      # found later, but no call to attribute it to


def test_a_long_running_earlier_call_makes_the_side_uncertain():
    events = timeline(call(3.0, "browser_click", 7.0, state_changing=True), sample(4.0),
                      call(6.0, "browser_type", 6.5, state_changing=True), sample(8.0), EFFECT)
    assert caused_after(EFFECT, events, 5.0) is None
    assert caused_after(EFFECT, events, 2.0) is True


def test_found_before_needs_a_sample_between_the_two_effects():
    first, second = effect(5.0, "notes.saved"), effect(9.0, "notes.titled")
    separated = timeline(first, sample(7.0, start=6.5), second)
    assert found_before(separated, first, second) is True
    assert found_before(separated, second, first) is False
    overlapping = timeline(sample(4.0), first, second)
    assert found_before(overlapping, first, second) is None
    assert found_before(overlapping, second, first) is None
    started_too_early = timeline(first, sample(7.0, start=4.9), second)
    assert found_before(started_too_early, first, second) is None
    same_sample = effect(5.0, "notes.titled")
    assert found_before(separated, first, same_sample) is None
