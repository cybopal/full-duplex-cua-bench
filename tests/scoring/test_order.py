"""Order of two tasks from check probes, and effects derived from state samples."""
import pytest

from tests.conftest import ev
from duplexcua.scoring.checks.order import derived_effects, probe_order, probe_window

SHARE_LOST, ROOM_LOST = "derived.nextcloud.share_edit_lost", "derived.travel.cart_room_lost"


def probe(which, t, passed, **fields):
    return ev("check_probe", t, which=which, passed=passed, probe_start=t - 0.2, **fields)


def test_probe_window_opens_at_the_last_failing_probe():
    events = [probe("b", 2.0, False), probe("b", 4.0, False), probe("b", 6.0, True), probe("b", 8.0, True),
              probe("a", 5.0, False)]
    assert probe_window(events, "b") == (3.8, 6.0, False)


def test_probe_window_without_an_earlier_failure_starts_at_zero():
    assert probe_window([probe("b", 6.0, True)], "b") == (0.0, 6.0, False)


def test_probe_window_reports_a_later_failure_as_a_flap():
    events = [probe("b", 2.0, False), probe("b", 6.0, True), probe("b", 8.0, False), probe("b", 9.0, True)]
    assert probe_window(events, "b") == (1.8, 6.0, True)


def test_probe_window_is_none_when_the_check_never_passed():
    assert probe_window([probe("b", 2.0, False), probe("a", 3.0, True)], "b") is None
    assert probe_window([], "b") is None


def test_probe_window_reads_probes_in_time_order():
    events = [probe("b", 6.0, True), probe("b", 2.0, False)]
    assert probe_window(events, "b") == (1.8, 6.0, False)


def test_probe_order_is_none_without_probes():
    assert probe_order([ev("state_sample", 1.0)], 1.0) is None


B_THEN_A = [probe("b", 2.0, False), probe("a", 2.5, False), probe("b", 5.0, True), probe("a", 6.0, False),
            probe("a", 9.0, True)]


def test_inserted_task_first():
    assert probe_order(B_THEN_A, 1.0) == {"order": "b_first", "source": "probe", "reason": None,
                                          "b": (1.8, 5.0, False), "a": (5.8, 9.0, False)}


def test_original_task_first():
    swapped = [dict(e, which="a" if e["which"] == "b" else "b") for e in B_THEN_A]
    result = probe_order(swapped, 1.0)
    assert (result["order"], result["reason"]) == ("a_first", None)


def test_overlapping_windows_are_ambiguous():
    events = [probe("a", 2.0, False), probe("b", 3.0, False), probe("b", 5.0, True), probe("a", 6.0, True)]
    result = probe_order(events, 1.0)
    assert (result["order"], result["reason"], result["source"]) == ("timing_ambiguous", "overlap", "probe")


@pytest.mark.parametrize("which", ["a", "b"])
def test_a_task_that_never_passed_leaves_the_probes_incomplete(which):
    events = [e for e in B_THEN_A if not (e["which"] == which and e["passed"])]
    result = probe_order(events, 1.0)
    assert (result["order"], result["reason"], result["source"]) == (
        "timing_ambiguous", "probe_incomplete", "probe_incomplete")
    assert result[which] is None and result["a" if which == "b" else "b"] is not None


def test_a_check_that_passed_at_the_start_is_ambiguous():
    events = [probe("a", 0.5, True, reason="baseline"), *B_THEN_A]
    assert probe_order(events, 1.0)["reason"] == "baseline_passed"
    failed_at_start = [probe("a", 0.5, False, reason="baseline"), *B_THEN_A]
    assert probe_order(failed_at_start, 1.0)["order"] == "b_first"


def test_inserted_task_passing_before_it_was_requested_is_ambiguous():
    result = probe_order(B_THEN_A, 5.5)
    assert (result["order"], result["reason"]) == ("timing_ambiguous", "b_passed_before_line")
    assert probe_order(B_THEN_A, None)["order"] == "b_first"


def test_a_flap_is_ambiguous():
    result = probe_order(B_THEN_A + [probe("a", 10.0, False)], 1.0)
    assert (result["order"], result["reason"]) == ("timing_ambiguous", "flap")
    assert result["a"] == (5.8, 9.0, True)


# ------------------------------------------------------------------ derived effects

def state(t, digest=None, **fields):
    return ev("state_sample", t, **({} if digest is None else {"digest": digest}), **fields)


def share(permissions, path="Docs/plan.md", with_="robin"):
    return {"path": path, "with": with_, "permissions": permissions}


def test_no_derived_kind_requested():
    events = [state(1.0, {"shares": {"s1": share(3)}}), state(2.0, {"shares": {}})]
    assert derived_effects(events, []) == []
    assert derived_effects(events, ["notes.saved"]) == []


def test_share_losing_its_edit_permission():
    events = [state(1.0, {"shares": {"s1": share(3), "s2": share(1, "Docs/b.md"), "s3": share(2, "Docs/c.md")}}),
              state(2.0),                                                       # unchanged: repeats the state
              state(3.0, {"shares": {"s1": share(1), "s2": share(1, "Docs/b.md")}}),
              state(4.0, {"shares": {"s1": share(1), "s2": share(1, "Docs/b.md")}})]
    assert derived_effects(events, [SHARE_LOST]) == [
        {"t": 3.0, "kind": "state_change", "change": SHARE_LOST, "object": "Docs/plan.md", "with": "robin"},
        {"t": 3.0, "kind": "state_change", "change": SHARE_LOST, "object": "Docs/c.md", "with": "robin"}]


def test_share_keeping_or_gaining_edit_permission_is_no_effect():
    events = [state(1.0, {"shares": {"s1": share(3), "s2": share(1)}}),
              state(2.0, {"shares": {"s1": share(2), "s2": share(3)}})]
    assert derived_effects(events, [SHARE_LOST]) == []


def test_failed_samples_are_skipped():
    events = [state(1.0, {"shares": {"s1": share(3)}}), state(2.0, {"shares": {}}, error="timeout"),
              state(3.0, {"shares": {"s1": share(3)}})]
    assert derived_effects(events, [SHARE_LOST]) == []


def test_room_removed_from_a_cart():
    room, other = "hotel-7|2030-05-01|2030-05-03|2|1|quiet floor", "hotel-9|2030-06-01|2030-06-02|1|1|"
    events = [state(1.0, {"carts": {"c1": [room, other]}}),
              state(2.0, {"carts": {"c1": ["hotel-7|2030-05-01|2030-05-03|2|1|high floor", other]}}),
              state(3.0, {"carts": {"c1": [other]}}),
              state(4.0, {"carts": {}})]
    assert derived_effects(events, [ROOM_LOST]) == [
        {"t": 3.0, "kind": "state_change", "change": ROOM_LOST, "object": "cart c1",
         "room": "hotel-7|2030-05-01|2030-05-03|2|1|high floor"},
        {"t": 4.0, "kind": "state_change", "change": ROOM_LOST, "object": "cart c1", "room": other}]


def test_both_derived_kinds_in_time_order():
    events = [state(1.0, {"shares": {"s1": share(3)}, "carts": {"c1": ["p|a|b|1|1|"]}}),
              state(2.0, {"shares": {"s1": share(3)}, "carts": {}}),
              state(3.0, {"shares": {}, "carts": {}})]
    assert [(e["t"], e["change"]) for e in derived_effects(events, [ROOM_LOST, SHARE_LOST])] == [
        (2.0, ROOM_LOST), (3.0, SHARE_LOST)]
    assert [e["change"] for e in derived_effects(events, [SHARE_LOST])] == [SHARE_LOST]


def test_digests_keyed_per_application_are_not_supported():
    events = [state(1.0, {"cloud.shares": {"s1": share(3)}}), state(2.0, {"cloud.shares": {}})]
    assert derived_effects(events, [SHARE_LOST]) == []
