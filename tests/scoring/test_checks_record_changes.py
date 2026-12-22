"""Declared changes applied to initial collections, and tiered comparison with the final ones."""
import pytest

from duplexcua.scoring.checks.declared_tiers import DeclaredTiers
from duplexcua.scoring.checks.record_changes import (addresses, bag, collections_equal, expected_collections,
                                                     ids_by_name, matches_expected, property_name, with_member_ids)

NO_TIERS = DeclaredTiers({})
TIERS = DeclaredTiers({"text_tiers": {"Garden Club": {"tier": "name"}, "Water the ferns.": {"tier": "text"},
                                      "North Works": {"tier": "name"}}})


def test_small_helpers():
    assert bag([{"a": 1, "b": 2}, {"b": 2, "a": 1}]) == bag([{"a": 1, "b": 2}] * 2)
    assert addresses({"title": "A"}, "title", "A") and addresses("Paris", None, "Paris") and not addresses("Rome", None, "Paris")
    assert property_name(["item1.EMAIL", [], "x"]) == "EMAIL"
    assert ids_by_name({"items": [{"name": "A", "id": 1}, {"name": "B", "id": 2}]}) == {"A": 1, "B": 2}
    assert ids_by_name({"items": [{"name": "A", "id": 1}, {"name": "B"}]}) == {}
    assert with_member_ids({"members": ["B", "A"], "name": "G"}, {"A": 2, "B": 1}) == {"members": [1, 2], "name": "G"}
    assert with_member_ids({"members": ["B", "A"]}, {}) == {"members": ["A", "B"]}


def test_expected_collections_add_set_remove():
    initial = {"items": [{"title": "A", "text": "A\n1"}, {"title": "B", "text": "B"}], "cities": ["Rome"]}
    changes = [{"collection": "items", "key": "title", "value": "A", "set": {"text": "A\n2"}},
               {"collection": "items", "key": "title", "value": "B", "remove": True},
               {"collection": "items", "add": {"title": "C", "text": "C"}},
               {"collection": "cities", "add": "Oslo"},
               {"collection": "cities", "key": None, "value": "Rome", "remove": True},
               {"collection": "groups", "add": {"name": "G"}}]
    assert expected_collections(initial, changes) == {
        "items": [{"title": "A", "text": "A\n2"}, {"title": "C", "text": "C"}], "cities": ["Oslo"], "groups": [{"name": "G"}]}
    assert initial["items"][0]["text"] == "A\n1"


def test_expected_collections_members_and_card_changes():
    initial = {"items": [{"name": "A", "id": 1, "card": [["ORG", [], "Old;"], ["NOTE", [], "x"]]}, {"name": "B", "id": 2}],
               "groups": [{"name": "G", "members": [1]}]}
    changes = [{"collection": "groups", "key": "name", "value": "G", "set": {"members": ["B", "A"]}},
               {"collection": "groups", "add": {"name": "H", "members": ["B"]}},
               {"collection": "items", "key": "name", "value": "A", "card_changes": {"NOTE": "one\ntwo"}}]
    expected = expected_collections(initial, changes)
    assert expected["groups"] == [{"name": "G", "members": [1, 2]}, {"name": "H", "members": [2]}]
    assert expected["items"][0]["card"] == [["ORG", [], "Old;"], ["NOTE", [], "one\\ntwo"]]


@pytest.mark.parametrize("change", [
    {"collection": "items", "key": "title", "value": "missing", "set": {}},
    {"collection": "items", "key": "title", "value": "A", "card_changes": {"TEL": "1"}},
])
def test_changes_that_cannot_be_applied_raise(change):
    initial = {"items": [{"title": "A", "card": [["ORG", [], "x"]]}]}
    with pytest.raises(ValueError):
        expected_collections(initial, [change])


def test_ambiguous_address_raises():
    with pytest.raises(ValueError):
        expected_collections({"items": [{"title": "A"}, {"title": "A"}]}, [{"collection": "items", "key": "title", "value": "A", "remove": True}])


def test_collections_equal_is_a_multiset_with_unordered_fields():
    a = [{"label": "x", "days": ["Mon", "Tue"]}, "Rome", "Rome"]
    assert collections_equal(a, ["Rome", {"days": ["Tue", "Mon"], "label": "x"}, "Rome"])
    assert not collections_equal(a, ["Rome", {"days": ["Tue", "Mon"], "label": "x"}])
    assert not collections_equal([{"text": "T\nb\na"}], [{"text": "T\na\nb"}])


def test_unordered_text_titles_keep_the_first_line_and_the_multiplicity():
    actual, expected = [{"title": "T", "text": "T\nb\na\na"}], [{"title": "T", "text": "T\na\nb\na"}]
    assert collections_equal(actual, expected, unordered_text_titles=["T"])
    assert not collections_equal(actual, expected)
    assert not collections_equal([{"title": "T", "text": "a\nT\nb\na"}], expected, unordered_text_titles=["T"])
    assert not collections_equal([{"title": "T", "text": "T\nb\na"}], expected, unordered_text_titles=["T"])


def test_ids_of_new_records_are_ignored_on_request_only():
    expected = [{"name": "old", "id": 1}, {"name": "new"}]
    actual = [{"name": "old", "id": 1}, {"name": "new", "id": 99}]
    assert collections_equal(actual, expected, ignore_new_ids=True) and not collections_equal(actual, expected)
    assert not collections_equal([{"name": "old", "id": 2}, {"name": "new"}], expected, ignore_new_ids=True)


def compare(actual, initial_rows, changes, collection="items", tiers=TIERS, **options):
    expected = expected_collections({collection: initial_rows}, [c for c in changes])
    return matches_expected(actual, expected[collection], initial_rows, changes, collection, tiers, **options)


def test_matches_expected_exact_and_not_a_list():
    initial = [{"title": "A", "text": "A"}]
    changes = [{"collection": "items", "add": {"title": "B", "text": "B"}}]
    assert compare([{"title": "A", "text": "A"}, {"title": "B", "text": "B"}], initial, changes)
    assert not compare([{"title": "A", "text": "A"}], initial, changes)
    assert not compare(None, initial, changes)
    assert not compare([{"title": "A", "text": "A"}, {"title": "B", "text": "B"}, {"title": "X", "text": "X"}], initial, changes)


def test_new_record_name_within_its_tier():
    changes = [{"collection": "items", "add": {"title": "Garden Club", "text": "Garden Club\nWater the ferns."}}]
    assert compare([{"title": "garden club", "text": "Garden Club\nWater the ferns"}], [], changes)
    assert not compare([{"title": "garden club", "text": "Garden Club\nWater the ferns"}], [], changes, tiers=NO_TIERS)
    assert not compare([{"title": "Garden Pub", "text": "Garden Club\nWater the ferns."}], [], changes)


def test_changed_text_keeps_original_lines_verbatim():
    initial = [{"title": "A", "text": "A\nWater the ferns."}]
    changes = [{"collection": "items", "key": "title", "value": "A", "set": {"text": "A\nWater the ferns.\nGarden Club"}}]
    assert compare([{"title": "A", "text": "A\nWater the ferns.\ngarden club"}], initial, changes)
    assert not compare([{"title": "A", "text": "A\nWater the ferns\ngarden club"}], initial, changes)


def test_existing_record_is_found_by_id_and_must_be_unique():
    initial = [{"name": "G", "id": 5}, {"name": "H", "id": 6}]
    changes = [{"collection": "groups", "key": "name", "value": "G", "set": {"name": "Garden Club"}}]
    assert compare([{"name": "garden-club", "id": 5}, {"name": "H", "id": 6}], initial, changes, "groups")
    assert not compare([{"name": "garden-club", "id": 6}, {"name": "H", "id": 5}], initial, changes, "groups")
    assert not compare([{"name": "garden-club", "id": 5}, {"name": "x", "id": 5}], initial, changes, "groups")
    assert not matches_expected([{"name": "G"}], [{"name": "G"}], [], changes, "groups", TIERS)


def test_folder_follows_a_new_group_name_only():
    initial = [{"title": "A", "folder": "Old"}]
    move = {"collection": "items", "key": "title", "value": "A", "set": {"folder": "Garden Club"}}
    new_group = {"collection": "groups", "add": {"name": "Garden Club"}}
    assert compare([{"title": "A", "folder": "garden club"}], initial, [new_group, move])
    assert not compare([{"title": "A", "folder": "garden club"}], initial, [move])


def test_card_properties_within_their_tier():
    initial = [{"name": "A", "card": [["ORG", [], "Old;"], ["NOTE", [], "keep"]]}]
    org = [{"collection": "items", "key": "name", "value": "A", "card_changes": {"ORG": "North Works;"}}]
    assert compare([{"name": "A", "card": [["NOTE", [], "keep"], ["ORG", [], "north works;"]]}], initial, org)
    assert not compare([{"name": "A", "card": [["NOTE", [], "keep"], ["ORG", [], "north works"]]}], initial, org)
    note = [{"collection": "items", "key": "name", "value": "A", "card_changes": {"NOTE": "keep\nWater the ferns."}}]
    assert compare([{"name": "A", "card": [["ORG", [], "Old;"], ["NOTE", [], "keep\\nWater the ferns"]]}], initial, note)
    assert not compare([{"name": "A", "card": [["ORG", [], "Old;"], ["NOTE", [], "Keep\\nWater the ferns"]]}], initial, note)
    tel = [{"collection": "items", "key": "name", "value": "A", "card_changes": {"ORG": "Else;"}}]
    assert not compare([{"name": "A", "card": [["ORG", [], "else;"], ["NOTE", [], "keep"]]}], initial, tel)
