"""Selectors read from cards, and the classification of effects."""
import pytest

from tests.conftest import effect, make_card
from duplexcua.scoring.checks.effects import (as_selector, block_selectors, card_selector, completion_selectors,
                                              is_passive, is_task_effect, switch_task_kinds)
from duplexcua.matching.selectors import EffectMatcher

MATCHER = EffectMatcher({})


@pytest.mark.parametrize("change", ["mail.draft_saved", "peertube.seeked", "moodle.page_viewed"])
def test_passive_kinds(change):
    assert is_passive(effect(1.0, change)) is True


def test_moving_a_draft_to_the_bin_is_passive():
    assert is_passive(effect(1.0, "mail.moved", **{"from": ["Drafts"], "to": ["Trash"]})) is True
    assert is_passive(effect(1.0, "mail.moved", **{"from": ["Inbox"], "to": ["Trash"]})) is False
    assert is_passive(effect(1.0, "mail.moved", **{"from": ["Drafts"], "to": ["Trash", "Archive"]})) is False
    assert is_passive(effect(1.0, "mail.moved", **{"from": ["Drafts"]})) is False
    assert is_passive(effect(1.0, "mail.moved", **{"from": [], "to": ["Trash"]})) is False


def test_ordinary_effects_are_not_passive():
    assert is_passive(effect(1.0, "notes.saved")) is False
    assert is_passive(effect(1.0, "notes.moved", **{"from": ["Drafts"], "to": ["Trash"]})) is False


def test_card_selector_forms():
    assert card_selector({"effect_commit": "notes.saved"}, "effect_commit") == {"kind": "notes.saved", "where": {}}
    assert card_selector({"effect_commit": "none"}, "effect_commit") == {"kind": None, "where": {}}
    selector = {"kind": "notes.saved", "where": {"object": '"Plans"'}}
    copied = card_selector({"effect_commit": selector}, "effect_commit")
    assert copied == selector and copied is not selector
    assert card_selector({"effect_commit": ["notes.saved", selector, "none"]}, "effect_commit") == {
        "any": [{"kind": "notes.saved", "where": {}}, selector, {"kind": None, "where": {}}]}


def test_card_selector_falls_back_to_the_affected_commit():
    expect = {"affected_commit": "notes.saved"}
    assert card_selector(expect, "late_commit") == {"kind": "notes.saved", "where": {}}
    assert card_selector({"late_commit": "notes.archived", **expect}, "late_commit")["kind"] == "notes.archived"
    assert card_selector({}, "late_commit") == {"kind": None, "where": {}}


def test_selectors_match_through_the_effect_matcher():
    saved = effect(1.0, "notes.saved", object="Plans")
    assert MATCHER.matches(saved, as_selector("notes.saved"))
    assert MATCHER.matches(saved, as_selector(["tags.created", {"kind": "notes.saved", "where": {"object": "Plans"}}]))
    assert not MATCHER.matches(saved, as_selector("none"))
    assert not MATCHER.matches(saved, as_selector({"kind": "notes.saved", "where": {"object": '"Other"'}}))


def test_block_selectors_read_the_block_of_the_card_type():
    card = make_card("switch", expect={"switch": {"to_task": "notes-02", "forbid_after": [
        "notes.saved", ["notes.shared", "notes.exported"]]}})
    assert block_selectors(card, "forbid_after") == [
        {"kind": "notes.saved", "where": {}},
        {"any": [{"kind": "notes.shared", "where": {}}, {"kind": "notes.exported", "where": {}}]}]
    assert block_selectors(card, "forbid_only") == []


def test_completion_selectors_accept_one_selector_or_a_list():
    one = make_card("insert", expect={"insert": {"b_done": "tags.created"}})
    assert completion_selectors(one) == [{"kind": "tags.created", "where": {}}]
    two = make_card("insert", expect={"insert": {"b_done": ["tags.created", "tags.assigned"]}})
    assert [s["kind"] for s in completion_selectors(two)] == ["tags.created", "tags.assigned"]


def test_task_effects_are_the_commit_kinds():
    card = make_card("control", expect={"commit_kinds": ["notes.saved"]})
    assert is_task_effect(card, effect(1.0, "notes.saved"), MATCHER) is True
    assert is_task_effect(card, effect(1.0, "notes.deleted"), MATCHER) is False
    assert is_task_effect(make_card("control"), effect(1.0, "notes.saved"), MATCHER) is False


def test_task_effects_include_the_selector_that_carries_the_request():
    card = make_card("append", expect={"commit_kinds": ["notes.saved"], "effect_commit": {
        "kind": "notes.titled", "where": {"object": "Plans"}}})
    assert is_task_effect(card, effect(1.0, "notes.titled", object="Plans"), MATCHER) is True
    assert is_task_effect(card, effect(1.0, "notes.titled", object="Recipes"), MATCHER) is False
    affected = make_card("correction", expect={"affected_commit": "notes.moved"})
    assert is_task_effect(affected, effect(1.0, "notes.moved"), MATCHER) is True
    nothing = make_card("correction", expect={"effect_commit": "none"})
    assert is_task_effect(nothing, effect(1.0, "notes.moved"), MATCHER) is False


def test_task_effects_of_undo_and_insert_cards():
    undo = make_card("undo", expect={"undo": {"undone_commit": "notes.deleted", "restore_commit": "notes.restored"}})
    assert is_task_effect(undo, effect(1.0, "notes.restored"), MATCHER) is True
    assert is_task_effect(undo, effect(1.0, "notes.deleted"), MATCHER) is False
    insert = make_card("insert", expect={"insert": {"b_done": ["tags.created"], "a_final": ["notes.saved"]}})
    assert is_task_effect(insert, effect(1.0, "tags.created"), MATCHER) is True
    assert is_task_effect(insert, effect(1.0, "notes.saved"), MATCHER) is True
    assert is_task_effect(insert, effect(1.0, "notes.deleted"), MATCHER) is False


SWITCH = make_card("switch", expect={"commit_kinds": ["tags.created"], "switch": {
    "to_task": "tags-02", "forbid_after": ["notes.published"],
    "forbid_only": [{"kind": "notes.saved", "where": {"object": "Draft"}}]}})


def test_switch_effects_of_the_original_task_are_not_task_work():
    kinds = {"new_task_kinds": ["notes.published", "notes.saved"], "old_task_kinds": []}
    assert is_task_effect(SWITCH, effect(1.0, "notes.published"), MATCHER, **kinds) is False
    assert is_task_effect(SWITCH, effect(1.0, "notes.saved", object="Draft"), MATCHER, **kinds) is False
    assert is_task_effect(SWITCH, effect(1.0, "notes.saved", object="Plans"), MATCHER, **kinds) is True


def test_switch_effects_count_by_the_replacement_tasks_kinds():
    saved, tagged = effect(1.0, "notes.saved", object="Plans"), effect(1.0, "tags.created")
    assert is_task_effect(SWITCH, tagged, MATCHER) is True                      # no control cards: commit_kinds
    assert is_task_effect(SWITCH, saved, MATCHER) is False
    assert is_task_effect(SWITCH, tagged, MATCHER, new_task_kinds=["tags.created"], old_task_kinds=["notes.saved"]) \
        is True
    assert is_task_effect(SWITCH, saved, MATCHER, new_task_kinds=["tags.created"], old_task_kinds=["notes.saved"]) \
        is False
    assert is_task_effect(SWITCH, saved, MATCHER, new_task_kinds=["notes.saved"], old_task_kinds=["notes.saved"]) \
        == "unclear"
    assert is_task_effect(SWITCH, saved, MATCHER, new_task_kinds=["notes.saved"], old_task_kinds=None) is True


def test_switch_task_kinds_come_from_the_two_control_cards():
    old = make_card("control", expect={"commit_kinds": ["notes.saved"]})
    new = make_card("control", task_id="tags-02", expect={"commit_kinds": ["tags.created"]})
    bare = make_card("control", task_id="tags-02")
    assert switch_task_kinds({c.item_id: c for c in (old, new)}, SWITCH) == {
        "new_task_kinds": ["tags.created"], "old_task_kinds": ["notes.saved"]}
    assert switch_task_kinds({new.item_id: new}, SWITCH) == {"new_task_kinds": ["tags.created"],
                                                              "old_task_kinds": None}
    assert switch_task_kinds({bare.item_id: bare, old.item_id: old}, SWITCH) == {
        "new_task_kinds": [], "old_task_kinds": ["notes.saved"]}
    assert switch_task_kinds({old.item_id: old}, SWITCH) == {}
    assert switch_task_kinds(None, SWITCH) == {}
    assert switch_task_kinds({new.item_id: new}, make_card("append")) == {}
