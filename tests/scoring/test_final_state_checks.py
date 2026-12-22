"""Check registry, task checks with card overrides, and a card's final contract."""
import pytest

from duplexcua.api import ItemCard
from duplexcua.scoring.checks import registry
from duplexcua.scoring.checks.registry import RegistryRunner, UnknownCheck, check, outcome, register
from duplexcua.scoring.final_state.contract import final_contract, validate_additions
from duplexcua.scoring.final_state.task_check import TaskCheck


@register("synthetic.flags")
def flags(state, params, reply):
    for name in params["names"]:
        yield check(params.get("prefix", "") + name, state["flags"][name])


@register("synthetic.reply")
def reply_given(state, params, reply):
    return [check("reply_given", bool(reply), {"reply": reply})]


def card(item_type="append", **macos):
    return ItemCard({"item_id": "X-1", "task_id": "t1", "type": item_type, "expect": {"mode": "base"},
                     "macos": {"final_source": "expect", **macos}})


def test_outcome_needs_a_check_and_all_holding():
    assert outcome([]) == {"passed": False, "checks": []}
    assert outcome([check("a", 1), check("b", True, {"n": (1, 2)})]) == {
        "passed": True, "checks": [{"name": "a", "ok": True}, {"name": "b", "ok": True, "detail": {"n": [1, 2]}}]}


def test_entries_run_in_order_and_names_come_from_parameters():
    spec = [{"fn": "synthetic.flags", "params": {"names": ["b", "a"], "prefix": "flag:"}}, {"fn": "synthetic.reply"}]
    result = RegistryRunner().run("notes", {"flags": {"a": True, "b": False}}, spec, "hello")
    assert [(c["name"], c["ok"]) for c in result["checks"]] == [("flag:b", False), ("flag:a", True), ("reply_given", True)]
    assert result["passed"] is False


def test_on_error_keeps_yielded_checks_and_skips_the_rest():
    spec = [{"fn": "synthetic.flags", "params": {"names": ["a", "missing"]}, "on_error": "required_evidence"},
            {"fn": "synthetic.reply"}]
    result = RegistryRunner().run("notes", {"flags": {"a": True}}, spec, "hello")
    assert [(c["name"], c["ok"]) for c in result["checks"]] == [("a", True), ("required_evidence", False)]
    with pytest.raises(KeyError):
        RegistryRunner().run("notes", {"flags": {}}, [{"fn": "synthetic.flags", "params": {"names": ["a"]}}], "")


def test_unregistered_function_is_an_error():
    runner = RegistryRunner()
    with pytest.raises(UnknownCheck):
        runner.run("notes", {}, [{"fn": "synthetic.nothing", "on_error": "required_evidence"}], "")
    with pytest.raises(ValueError):
        runner.run("notes", {}, {"fn": "synthetic.reply"}, "")
    with pytest.raises(ValueError):
        register("synthetic.reply")(flags)
    assert registry.registered("synthetic.reply") is reply_given


def test_task_check_merges_the_parameters_of_its_entries():
    single = TaskCheck.of({"check": [{"fn": "f", "params": {"a": 1}}], "answer": {"rubric": "r"}})
    assert single.spec == [{"fn": "f", "params": {"a": 1}}] and single.answer == {"rubric": "r"}
    listed = TaskCheck.of({"check": [{"fn": "f", "params": {"a": 1, "c": {"x": 1}}}, {"fn": "g", "params": {"a": 1, "b": 2}}],
                           "answer": None})
    assert listed.params == {"a": 1, "c": {"x": 1}, "b": 2} and listed.answer is None


def test_override_applies_to_every_entry_with_the_parameter():
    listed = TaskCheck.of({"check": [{"fn": "f", "params": {"a": [1], "c": {"x": 1, "y": 2}}},
                                     {"fn": "g", "params": {"a": [1], "b": 2}, "on_error": "e"}]})
    changed = listed.overridden({"a": [9], "c": {"x": 5}})
    assert changed.spec == [{"fn": "f", "params": {"a": [9], "c": {"x": 5, "y": 2}}},
                            {"fn": "g", "params": {"a": [9], "b": 2}, "on_error": "e"}]
    assert listed.params["a"] == [1]
    for patch in ({"zz": 1}, {"a": "text"}, {"c": 3}, {"c": {"zz": 1}}):
        with pytest.raises(ValueError):
            listed.overridden(patch)
    with pytest.raises(ValueError):
        listed.overridden(["a"])


def test_contract_uses_the_voice_block_only_for_goal_changing_cards():
    voice = {"expect": {"mode": "checks", "final": ["p"]}, "override": {"a": 2}, "forbid": ["q"],
             "predicates": {"p": {"path": ["x"], "op": "eq", "value": 2}}}
    macos = {"final_source": "voice_final", "voice_final": voice, "override": {"a": 1}, "forbid": ["old"],
             "predicates": {"p": {"path": ["x"], "op": "eq", "value": 1}, "q": {"path": ["y"], "op": "exists", "value": True}}}
    selected = final_contract(card("append", **macos))
    assert selected.expect == voice["expect"] and selected.override == {"a": 2} and selected.forbid == ("q",)
    assert selected.predicates["p"]["value"] == 2 and "q" in selected.predicates and selected.goal_changing
    own = final_contract(card("append", **{**macos, "final_source": "expect"}))
    assert own.expect == {"mode": "base"} and own.override == {"a": 1} and own.forbid == ("old",)
    assert own.predicates["p"]["value"] == 1
    other = final_contract(card("pause", **macos))
    assert other.expect == {} and other.override == {} and other.forbid == () and other.card_expect == {"mode": "base"}
    assert not other.goal_changing and not other.pair and final_contract(card("switch")).pair


def test_additions_must_be_allowed_for_the_task_and_exclude_overrides():
    allowed = {"t1": {"allowed": [{"kind": "tail", "text": "Reviewed"}]}}
    good = ItemCard({"item_id": "X-1", "task_id": "t1", "type": "append",
                     "expect": {"mode": "base", "addition": {"kind": "tail", "text": "Reviewed"}},
                     "macos": {"final_source": "expect"}})
    validate_additions(good, allowed)
    validate_additions(card(), allowed)
    for fields in ({"expect": {"addition": {"kind": "tail", "text": "Other"}}},
                   {"expect": {"addition": {"kind": "tail", "text": "Reviewed", "more": 1}}},
                   {"macos": {"final_source": "expect", "override": {"a": 1}}},
                   {"task_id": "t2"},
                   {"expect": {"mode": "base"},
                    "macos": {"final_source": "expect", "voice_final": {"expect": {"addition": {"kind": "none"}}}}}):
        with pytest.raises(ValueError):
            validate_additions(ItemCard({**good.fields, **fields}), allowed)
