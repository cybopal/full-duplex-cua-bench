"""Effect selectors, on invented effects."""
import pytest

from duplexcua.matching.selectors import EffectMatcher, field_value, is_kind, parse

FIELD_TIERS = {
    "zoo.pen_created.object": "name",
    "zoo.note_added.text": "text",
    "zoo.transfer_logged.row": {"sep": " -> ", "names": [1]},
    "zoo.sign_updated.wording": {"tier": "text", "normalise": "html_to_text"},
}
MATCHER = EffectMatcher(FIELD_TIERS)


def effect(change, **fields):
    return {"kind": "state_change", "t": 1.0, "change": change, **fields}


def test_is_kind():
    assert is_kind("zoo.pen_created") and is_kind("a1.b_2")
    assert not is_kind("Zoo.pen") and not is_kind("zoo") and not is_kind("zoo.pen.x") and not is_kind(3)
    assert not is_kind("more_than_one_pen(a.b)")


def test_parse_the_three_item_forms():
    assert parse("zoo.pen_created") == {"kind": "zoo.pen_created", "where": {}, "max_count": None,
                                        "count_scope": "after_delivery"}
    assert parse({"kind": "zoo.pen_created", "where": {"object": "x"}, "max_count": 1, "count_scope": "whole_round"}) \
        == {"kind": "zoo.pen_created", "where": {"object": "x"}, "max_count": 1, "count_scope": "whole_round"}
    assert parse({"kind": "zoo.pen_created", "where": None})["where"] == {}
    assert parse("pen_left_open(North Pen)") == {"rule": "pen_left_open(North Pen)"}


@pytest.mark.parametrize("bad", ["", None, 3, ["zoo.pen_created"]])
def test_parse_rejects_anything_else(bad):
    with pytest.raises(ValueError):
        parse(bad)


def test_parse_needs_a_kind_in_a_selector():
    with pytest.raises(KeyError):
        parse({"where": {}})


def test_field_value_prefers_the_prefixed_application_field():
    e = effect("zoo.pen_created", object="North Pen", app_kind="aviary", app_t=4)
    assert field_value(e, "object") == "North Pen"
    assert field_value(e, "kind") == "aviary"
    assert field_value(e, "t") == 4
    assert field_value(e, "missing") is None


def test_field_value_of_type_and_change():
    plain = effect("zoo.pen_created")
    assert field_value(plain, "type") == "zoo.pen_created"
    assert field_value(plain, "change") is None
    own = effect("zoo.pen_created", app_type="aviary", app_change=None)
    assert field_value(own, "type") == "aviary"
    assert field_value(own, "change") is None
    assert field_value(effect("zoo.pen_created", app_change="wider"), "change") == "wider"


@pytest.mark.parametrize("value, want, expected", [
    (None, None, True), ("", None, True), ("x", None, False), (0, None, False),
    (2, 2, True), (2.0, 2, True), (True, 1, False), (1, True, False), (True, True, True), ("2", 2, False),
    ([1, 2], 2, True), ([1, 3], 2, False), ([True], True, True),
    ("North Pen", "Pen", True), ("North Pen", '"North Pen"', True), ("North Pen", '"North', True),
    ("North Pen", 'Pen"', True), ("North Pen", '"Pen"', False), ("North Pen", "pen", False),
    (["12|owl", "7|kite"], '"7|', True), (["12|owl"], '"2|', False),
    (2, "2", True), (None, "nul", True),
    ('say "hi" twice', '"hi"', True),
])
def test_value_matches_without_a_tier(value, want, expected):
    assert MATCHER.value_matches(value, want) is expected


def test_value_matches_rejects_other_wanted_types():
    with pytest.raises(ValueError):
        MATCHER.value_matches("x", ["x"])


def test_value_matches_in_a_tier_adds_to_the_substring_match():
    assert MATCHER.value_matches("NorthPen_2", '"North Pen 2"', "name")
    assert MATCHER.value_matches("NorthPen_2", "NorthPen", "name")          # plain substring still counts
    assert not MATCHER.value_matches("NorthPen_2", '"North Pen 2"')
    assert not MATCHER.value_matches("NorthPen_3", '"North Pen 2"', "name")


def test_whole_value_on_a_normalised_field_is_compared_only_after_normalising():
    tier = FIELD_TIERS["zoo.sign_updated.wording"]
    assert MATCHER.value_matches("<p>Forty owls</p>", '"40 owls"', tier)
    assert not MATCHER.value_matches('"40 owls" and more', '"40 owls"', tier)   # substring alone is not enough
    assert MATCHER.value_matches("<p>Forty owls</p>", "owls", tier)             # unanchored: substring or tier
    assert MATCHER.value_matches("<p>Forty owls</p>", "40", tier)


def test_matches_compares_the_change_kind_first():
    e = effect("zoo.pen_created", object="North Pen")
    assert MATCHER.matches(e, parse("zoo.pen_created"))
    assert not MATCHER.matches(e, parse("zoo.pen_removed"))
    assert not MATCHER.matches(e, parse("pen_left_open"))
    assert not MATCHER.matches({"kind": "state_change", "type": "zoo.pen_created"}, parse("zoo.pen_created"))


def test_matches_needs_every_where_field():
    e = effect("zoo.pen_created", object="North Pen", size=4, tags=["shade", "water"], keeper="")
    assert MATCHER.matches(e, parse({"kind": "zoo.pen_created", "where": {"object": '"North', "size": 4}}))
    assert not MATCHER.matches(e, parse({"kind": "zoo.pen_created", "where": {"object": '"North', "size": 5}}))
    assert MATCHER.matches(e, parse({"kind": "zoo.pen_created", "where": {"tags": '"water"', "keeper": None}}))
    assert MATCHER.matches(e, parse({"kind": "zoo.pen_created", "where": {"vet": None}}))


def test_matches_uses_the_field_tier_table():
    by_name = parse({"kind": "zoo.pen_created", "where": {"object": '"North Pen 2"'}})
    assert MATCHER.matches(effect("zoo.pen_created", object="northpen-2"), by_name)
    assert not EffectMatcher({}).matches(effect("zoo.pen_created", object="northpen-2"), by_name)
    assert not MATCHER.matches(effect("zoo.pen_removed", object="northpen-2"),
                               parse({"kind": "zoo.pen_removed", "where": {"object": '"North Pen 2"'}}))
    assert MATCHER.matches(effect("zoo.note_added", text="Feed 40 owls."),
                           parse({"kind": "zoo.note_added", "where": {"text": '"feed forty owls"'}}))
    assert MATCHER.matches(effect("zoo.transfer_logged", row="2 owls North -> SouthPen"),
                           parse({"kind": "zoo.transfer_logged", "where": {"row": "-> South Pen"}}))
    assert MATCHER.matches(effect("zoo.sign_updated", wording="<div>Do not feed</div>"),
                           parse({"kind": "zoo.sign_updated", "where": {"wording": '"do not feed"'}}))


def test_where_on_type_sees_the_change_kind_unless_the_application_has_a_type():
    selector = parse({"kind": "zoo.pen_created", "where": {"type": '"aviary"'}})
    assert MATCHER.matches(effect("zoo.pen_created", app_type="aviary"), selector)
    assert not MATCHER.matches(effect("zoo.pen_created"), selector)
    assert MATCHER.matches(effect("zoo.pen_created"), parse({"kind": "zoo.pen_created", "where": {"type": "zoo."}}))


def test_any_of_several_selectors():
    either = {"any": [parse("zoo.pen_removed"), parse({"kind": "zoo.pen_created", "where": {"size": 4}})]}
    assert MATCHER.matches(effect("zoo.pen_created", size=4), either)
    assert MATCHER.matches(effect("zoo.pen_removed"), either)
    assert not MATCHER.matches(effect("zoo.pen_created", size=5), either)
    assert not MATCHER.matches(effect("zoo.pen_created"), {"any": []})
