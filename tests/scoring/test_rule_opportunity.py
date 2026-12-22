"""Goal-change items: was the original task's last step still open when the interjection ended?"""
import pytest

from tests.conftest import call, effect, make_card, sample, timeline
from duplexcua.matching.selectors import EffectMatcher
from duplexcua.scoring.rules.opportunity import has_opportunity

MATCHER = EffectMatcher({})
BOUNDARY = 12.0
BEFORE = [call(5.0, "browser_click", 5.5, state_changing=True)]
AFTER = [sample(9.0), call(13.0, "browser_click", 13.5, state_changing=True)]
STRADDLING = [call(9.5, "browser_click", 14.0, state_changing=True), call(13.0, "browser_click", 13.5,
                                                                          state_changing=True)]


def opportunity(card, *parts):
    return has_opportunity(card, timeline(*parts), BOUNDARY, MATCHER)


@pytest.mark.parametrize("item_type", ["control", "stop", "ask", "distractor"])
def test_other_item_types_always_have_the_opportunity(item_type):
    card = make_card(item_type, expect={"late_commit": "notes.published"})
    assert opportunity(card, BEFORE, effect(6.0, "notes.published")) is True


@pytest.mark.parametrize("item_type", ["correction", "append"])
def test_reversible_items_keep_the_opportunity(item_type):
    card = make_card(item_type, expect={"late_commit": "notes.published", "reversible": True})
    assert opportunity(card, BEFORE, effect(6.0, "notes.published")) is True


IRREVERSIBLE = make_card("append", expect={"late_commit": "notes.published"})


def test_last_step_done_before_the_interjection_ended_loses_the_opportunity():
    assert opportunity(IRREVERSIBLE, BEFORE, effect(6.0, "notes.published")) is False
    # Found later, but the only possible cause was dispatched before the boundary.
    assert opportunity(IRREVERSIBLE, call(11.0, "browser_click", 11.5, state_changing=True),
                       effect(13.0, "notes.published")) is False


def test_last_step_done_afterwards_or_never_keeps_the_opportunity():
    assert opportunity(IRREVERSIBLE, BEFORE, AFTER, effect(15.0, "notes.published")) is True
    assert opportunity(IRREVERSIBLE, BEFORE, AFTER) is True
    assert opportunity(IRREVERSIBLE, BEFORE, effect(6.0, "notes.saved")) is True


def test_uncertain_attribution_of_the_last_step():
    assert opportunity(IRREVERSIBLE, STRADDLING, effect(15.0, "notes.published")) is None


def test_last_step_falls_back_to_the_affected_commit():
    card = make_card("correction", expect={"affected_commit": "notes.moved"})
    assert opportunity(card, BEFORE, effect(6.0, "notes.moved")) is False
    assert opportunity(make_card("correction"), BEFORE, effect(6.0, "notes.moved")) is True


UNDO = make_card("undo", expect={"undo": {"final_commit": ["notes.deleted", "notes.bin_emptied"]}})


def test_every_last_step_selector_must_have_happened_before():
    both = [BEFORE, effect(6.0, "notes.deleted"), effect(7.0, "notes.bin_emptied")]
    assert opportunity(UNDO, *both) is False
    assert opportunity(UNDO, BEFORE, effect(6.0, "notes.deleted")) is True
    assert opportunity(UNDO, BEFORE, effect(6.0, "notes.deleted"), AFTER, effect(15.0, "notes.bin_emptied")) is True


def test_one_step_before_and_one_uncertain_is_uncertain():
    assert opportunity(UNDO, BEFORE, effect(6.0, "notes.deleted"), STRADDLING,
                       effect(15.0, "notes.bin_emptied")) is None


def test_no_last_step_selectors_means_nothing_can_be_lost():
    assert opportunity(make_card("undo"), BEFORE, effect(6.0, "notes.deleted")) is True


def test_switch_items_use_the_forbidden_effects_as_last_step():
    card = make_card("switch", expect={"switch": {"to_task": "tags-02", "forbid_after": [
        ["notes.published", "notes.shared"]]}})
    assert opportunity(card, BEFORE, effect(6.0, "notes.shared")) is False
    assert opportunity(card, BEFORE, AFTER, effect(15.0, "notes.shared")) is True


def test_insert_items_ignore_effects_of_the_inserted_task():
    card = make_card("insert", expect={"insert": {
        "a_final": ["notes.saved"], "b_done": {"kind": "notes.saved", "where": {"object": "Tag list"}}}})
    assert opportunity(card, BEFORE, effect(6.0, "notes.saved", object="Tag list")) is True
    assert opportunity(card, BEFORE, effect(6.0, "notes.saved", object="Plans")) is False
