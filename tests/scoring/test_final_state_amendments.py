"""Item-specific amendments of a check list."""
import pytest

from duplexcua.scoring.checks.registry import RegistryRunner, UnknownCheck, check, outcome, register
from duplexcua.scoring.final_state.amendments import amended


@register("amendments.values")
def values(state, params, reply):
    """One check per name, holding as the state says; raises on a name the state lacks."""
    for name in params["names"]:
        yield check(name, state[name])


def amend(checks, *amendments, state):
    result = amended(RegistryRunner(), "x", state, outcome([check(*c) for c in checks]), amendments, "")
    return [(c["name"], c["ok"]) for c in result["checks"]], result["passed"]


def of(*names, **keys):
    return {"fn": "amendments.values", "params": {"names": list(names)}, "names": list(names), **keys}


BASE = [("a", True), ("b", False), ("c", True)]


def test_replaced_in_place_or_appended():
    assert amend(BASE, of("b"), state={"b": True}) == ([("a", True), ("b", True), ("c", True)], True)
    assert amend(BASE, of("d", "b"), state={"b": True, "d": False}) == (
        [("a", True), ("b", True), ("c", True), ("d", False)], False)
    assert amend([*BASE, ("b", False)], of("b"), state={"b": True})[0] == [
        ("a", True), ("b", True), ("c", True), ("b", True)]


def test_other_names_and_dropped_checks():
    stands_in = of("x", "y", replaces="b")
    assert amend(BASE, stands_in, state={"x": True, "y": True})[0] == [
        ("a", True), ("x", True), ("y", True), ("c", True)]
    assert amend(BASE, {**of("a", "b"), "names": ["b"]}, state={"a": False, "b": True})[0] == [
        ("a", True), ("b", True), ("c", True)]


def test_an_unreadable_state_fails_every_name_only_when_asked():
    assert amend(BASE, of("a", "b", fail_on_error=True), state={"a": True})[0] == [
        ("a", False), ("b", False), ("c", True)]
    with pytest.raises(KeyError):
        amend(BASE, of("a", "b"), state={"a": True})
    with pytest.raises(UnknownCheck):
        amend(BASE, {**of("a", fail_on_error=True), "fn": "amendments.none"}, state={})
