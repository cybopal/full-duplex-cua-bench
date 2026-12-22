"""Reminders kept, deleted, added and edited."""
import copy

import pytest

from duplexcua.scoring.checks.registry import UnknownCheck
from tests.scoring.reminders_support import (BANNER_COLUMN, SECTION, TOKEN_COLUMN, collected, completed, items, lists,
                                             outcomes, reminder, run, state, token, token_map)

ADDED = {"added": [{"title": "Fetch water", "list": "Alpha"}, {"title": "Mend sail", "list": "Beta"}],
         "count_check": "two_added", "text_tiers": {"Fetch water": {"tier": "name"}}}
ALL_ADDED = {"two_added": True, "no_duplicates": True, "new_fields_exact": True, "correct_list_counts": True}
TARGET_CHECKS = [{"name": "done:", "check": "changed"}, {"name": "rest:", "check": "other_fields"},
                 {"name": "row:", "check": "row"}]
COMPLETING = {"targets": ["First"], "change": "completed", "change_required": True, "target_checks": TARGET_CHECKS}
NOTING = {"targets": ["First", "Third"], "change": "notes", "change_required": True, "target_checks": TARGET_CHECKS,
          "notes": {"First": "Bring two ropes", "Third": ""}, "notes_trimmed": True,
          "text_tiers": {"Bring two ropes": {"tier": "text"}}}


def final(*rows, **kwargs):
    return state(collected(list(rows), **kwargs))


def others(st, targets):
    (result,) = run("reminders.others_preserved", st, targets=targets)
    assert result["name"] == "all_originals_preserved"
    return result["ok"]


def test_others_preserved_ignores_the_targets_only():
    changed = [reminder("i1", "First", notes="edited"), *items()[1:]]
    assert others(final(*changed), ["First"]) is True
    assert others(final(*changed), []) is False
    assert others(final(*items()[:2]), ["First"]) is False
    assert others(final(*items()[1:]), ["First"]) is True
    retyped = [items()[0], reminder("i2", "Second", priority=5, extra={"ZFLAGGED": False}), items()[2]]
    assert others(final(*retyped), []) is False


def test_a_target_that_never_existed_is_an_error():
    with pytest.raises(KeyError):
        run("reminders.others_preserved", state(), targets=["Missing"])
    checks = run("reminders.item_deleted", state(), on_error="unreadable", title="Missing")
    assert [c["name"] for c in checks] == ["unreadable"]


def test_item_deleted():
    deleted = outcomes("reminders.item_deleted", final(*items()[1:]), title="First")
    assert deleted == {"exact_one_deleted": True, "deleted_title_absent": True}
    assert outcomes("reminders.item_deleted", state(), title="First") == {
        "exact_one_deleted": False, "deleted_title_absent": False}
    recreated = [*items()[1:], reminder("i9", "First", notes="one")]
    assert outcomes("reminders.item_deleted", final(*recreated), title="First") == {
        "exact_one_deleted": False, "deleted_title_absent": False}
    renamed = [items()[1], reminder("i3", "First", "L2")]
    assert outcomes("reminders.item_deleted", final(*renamed), title="First") == {
        "exact_one_deleted": True, "deleted_title_absent": False}
    assert outcomes("reminders.item_deleted", final(items()[2]), title="First") == {
        "exact_one_deleted": False, "deleted_title_absent": True}


def added(*new, base=None, **params):
    return outcomes("reminders.items_added", final(*(items() if base is None else base), *new), **{**ADDED, **params})


def test_items_added_as_declared():
    assert added(reminder("n1", "Fetch water"), reminder("n2", "Mend sail", "L2")) == ALL_ADDED


def test_title_tier_is_the_declared_one():
    assert added(reminder("n1", "fetch-water"), reminder("n2", "Mend sail", "L2")) == ALL_ADDED
    lower = added(reminder("n1", "Fetch water"), reminder("n2", "mend sail", "L2"))
    assert lower == {**ALL_ADDED, "no_duplicates": False, "new_fields_exact": False}


def test_wrong_number_of_new_items():
    one = added(reminder("n1", "Fetch water"))
    assert one == {"two_added": False, "no_duplicates": False, "new_fields_exact": False, "correct_list_counts": False}
    three = added(reminder("n1", "Fetch water"), reminder("n2", "Mend sail", "L2"), reminder("n3", "Fetch  water"))
    assert three == one
    replaced = added(reminder("n1", "Fetch water"), reminder("n2", "Mend sail", "L2"), base=items()[1:])
    assert replaced == {**ALL_ADDED, "two_added": False, "correct_list_counts": False}


def test_new_item_in_the_wrong_list():
    wrong = added(reminder("n1", "Fetch water", "L2"), reminder("n2", "Mend sail", "L2"))
    assert wrong == {**ALL_ADDED, "new_fields_exact": False, "correct_list_counts": False}


@pytest.mark.parametrize("fields", [
    {"notes": "x"}, {"priority": 1}, {"start": 3.0}, {"url": "u"}, {"alarms": [1]}, {"recurrence": True},
    {"due": {"year": 2030, "month": 1, "day": 2, "hour": None, "minute": None, "second": None}}, {"more": 1},
    {"extra": {"ZFLAGGED": 1}}, {"extra": {"ZPARENTREMINDER": "i1"}}, {"extra": {"ZFLAGGED": False}},
])
def test_new_item_with_anything_set_but_its_title(fields):
    result = added(reminder("n1", "Fetch water", **fields), reminder("n2", "Mend sail", "L2"))
    assert result == {**ALL_ADDED, "new_fields_exact": False}


def test_new_item_that_is_already_completed_or_lacks_a_column():
    done = completed(reminder("n1", "Fetch water"))
    assert added(done, reminder("n2", "Mend sail", "L2"))["new_fields_exact"] is False
    bare = reminder("n1", "Fetch water")
    del bare["extra"]["ZPARENTREMINDER"]
    assert added(bare, reminder("n2", "Mend sail", "L2"))["new_fields_exact"] is False


def test_existing_title_counts_as_a_duplicate():
    before = collected(items() + [reminder("i4", "Mend sail", "L2")])
    rows = before[SECTION]["native"]["items"] + [reminder("n1", "Fetch water"), reminder("n2", "Mend sail", "L2")]
    st = state(collected(rows), before)
    assert outcomes("reminders.items_added", st, **ADDED) == {**ALL_ADDED, "no_duplicates": False}


def test_a_declared_list_that_did_not_exist_is_an_error_after_three_checks():
    rows = [reminder("n1", "Fetch water"), reminder("n2", "Mend sail")]
    st = state(collected(items()[:2] + rows, lists()[:1]), collected(items()[:2], lists()[:1]))
    names = [c["name"] for c in run("reminders.items_added", st, on_error="unreadable", **ADDED)]
    assert names == ["two_added", "no_duplicates", "new_fields_exact", "unreadable"]


def test_targets_kept():
    kept = {"same_item_inventory": True, "unique_original_targets": True}
    assert outcomes("reminders.targets_kept", state(), targets=["First", "Third"]) == kept
    more = final(*items(), reminder("i9", "First", "L2"))
    assert outcomes("reminders.targets_kept", more, targets=["First"]) == {
        "same_item_inventory": False, "unique_original_targets": False}
    renamed = final(reminder("i1", "Other", notes="one"), *items()[1:])
    assert outcomes("reminders.targets_kept", renamed, targets=["First"]) == {
        "same_item_inventory": True, "unique_original_targets": False}


def completing(target, **params):
    return outcomes("reminders.targets_changed", final(target, *items()[1:]), **{**COMPLETING, **params})


def test_completed_target():
    tokens = token_map(completed=token(2), completionDate=token())
    done = completed(items()[0], **{TOKEN_COLUMN: tokens, BANNER_COLUMN: 4.0})
    assert completing(done) == {"done:First": True, "rest:First": True, "row:First": True}


def test_target_not_completed():
    assert completing(items()[0]) == {"done:First": False, "rest:First": True, "row:First": False}
    for at in (0, -1.0):
        assert completing(completed(items()[0], at=at)) == {"done:First": False, "rest:First": True, "row:First": False}


def test_completed_target_with_another_field_or_column_changed():
    assert completing(completed({**items()[0], "priority": 9})) == {
        "done:First": True, "rest:First": False, "row:First": True}
    assert completing(completed(items()[0], ZFLAGGED=1)) == {"done:First": True, "rest:First": True, "row:First": False}
    notes_token = completed(items()[0], **{TOKEN_COLUMN: token_map(notesDocument=token(2))})
    assert completing(notes_token)["row:First"] is False


def test_target_that_was_completed_before():
    done = completed(items()[0])
    st = state(collected([done, *items()[1:]]), collected([done, *items()[1:]]))
    assert outcomes("reminders.targets_changed", st, **COMPLETING) == {
        "done:First": True, "rest:First": True, "row:First": False}
    relaxed = outcomes("reminders.targets_changed", st, **{**COMPLETING, "change_required": False})
    assert relaxed == {"done:First": True, "rest:First": True, "row:First": True}


def test_target_that_is_gone_fails_every_check():
    gone = outcomes("reminders.targets_changed", final(*items()[1:]), **COMPLETING)
    assert gone == {"done:First": False, "rest:First": False, "row:First": False}


def noting(first, third, **params):
    rows = [reminder("i1", "First", notes=first, extra={TOKEN_COLUMN: token_map(notesDocument=token(2))}), items()[1],
            reminder("i3", "Third", "L2", notes=third)]
    initial = collected([items()[0], items()[1], reminder("i3", "Third", "L2", notes="old")])
    return outcomes("reminders.targets_changed", state(collected(rows), initial), **{**NOTING, **params})


def test_notes_set_and_cleared():
    assert noting("Bring two ropes", "") == {"done:First": True, "rest:First": True, "row:First": True,
                                             "done:Third": True, "rest:Third": True, "row:Third": True}


def test_notes_are_compared_in_their_declared_tier():
    assert noting("bring two ropes.", "")["done:First"] is True
    assert noting("Bring two rope", "")["done:First"] is False
    exact = noting("bring two ropes.", "", text_tiers={})
    assert exact["done:First"] is False and exact["row:First"] is False
    assert noting("Bring two ropes", " ")["done:Third"] is False


def test_surrounding_white_space_counts_when_notes_must_be_trimmed():
    assert noting("Bring two ropes\n", "")["done:First"] is False
    assert noting("Bring two ropes\n", "", notes_trimmed=False)["done:First"] is True


def test_notes_left_as_they_were():
    kept = noting("one", "old")
    assert kept == {"done:First": False, "rest:First": True, "row:First": False,
                    "done:Third": False, "rest:Third": True, "row:Third": False}


def test_expected_notes_that_were_already_there_are_no_edit():
    rows = [reminder("i1", "First", notes="Bring two ropes"), *items()[1:]]
    st = state(collected(rows), collected(rows))
    params = {**NOTING, "targets": ["First"]}
    assert outcomes("reminders.targets_changed", st, **params) == {
        "done:First": True, "rest:First": True, "row:First": False}
    relaxed = outcomes("reminders.targets_changed", st, **{**params, "change_required": False})
    assert relaxed["row:First"] is True


def test_notes_edit_with_a_completion_token_advanced():
    tokens = {TOKEN_COLUMN: token_map(completed=token(2))}
    rows = [reminder("i1", "First", notes="Bring two ropes", extra=tokens), *items()[1:]]
    result = outcomes("reminders.targets_changed", state(collected(rows)), **{**NOTING, "targets": ["First"]})
    assert result == {"done:First": True, "rest:First": True, "row:First": False}


def test_target_checks_select_and_name_the_checks():
    only = [{"name": "extra/", "check": "row"}, {"name": "value/", "check": "changed"}]
    done = completed(items()[0])
    checks = run("reminders.targets_changed", final(done, *items()[1:]), **{**COMPLETING, "target_checks": only})
    assert [(c["name"], c["ok"]) for c in checks] == [("extra/First", True), ("value/First", True)]


def test_unknown_change_or_target_check_is_a_specification_error():
    with pytest.raises(UnknownCheck):
        run("reminders.targets_changed", state(), on_error="unreadable", **{**COMPLETING, "change": "moved"})
    with pytest.raises(UnknownCheck):
        run("reminders.targets_changed", state(), on_error="unreadable",
            **{**COMPLETING, "target_checks": [{"name": "x:", "check": "nothing"}]})


def test_unreadable_store_is_an_error_in_every_function():
    broken = state()
    broken[SECTION]["native"]["complete"] = False
    before = copy.deepcopy(state())
    before["initial"]["collect_errors"] = ["x"]
    calls = (("reminders.others_preserved", {"targets": []}), ("reminders.item_deleted", {"title": "First"}),
             ("reminders.items_added", ADDED), ("reminders.targets_kept", {"targets": []}),
             ("reminders.targets_changed", COMPLETING))
    for st in (broken, before):
        for fn, params in calls:
            assert [c["name"] for c in run(fn, st, on_error="unreadable", **params)] == ["unreadable"]


STRICT = {**NOTING, "target_checks": [TARGET_CHECKS[0], TARGET_CHECKS[2]], "change_required": False,
          "notes": {"First": "one", "Third": ""}, "text_tiers": {}, "strict_targets": {"columns_kept": True}}


def test_strict_targets_raise_instead_of_failing():
    def names(st, **params):
        return [(c["name"], c["ok"]) for c in run("reminders.targets_changed", st, "unreadable", **{**STRICT, **params})]
    kept = [("done:First", True), ("row:First", True), ("done:Third", True), ("row:Third", True)]
    assert names(state()) == kept
    unreadable = [("unreadable", False)]
    assert names(final(*items()[1:])) == unreadable
    twice = [*items(), reminder("i9", "First")]
    assert names(state(collected(twice), collected(twice))) == unreadable
    row_failed = [("done:First", True), ("row:First", False), *kept[2:]]
    grown = [reminder("i1", "First", notes="one", extra={"ZNEW": 1}), *items()[1:]]
    assert names(final(*grown)) == row_failed
    shrunk = items()
    del shrunk[0]["extra"]["ZFLAGGED"]
    assert names(final(*shrunk)) == unreadable
    assert names(final(*shrunk), strict_targets={"columns_kept": False}) == row_failed


def test_a_reminder_completed_or_reopened():
    def row(st):
        (result,) = run("reminders.completed_or_untouched", st, "unreadable", title="First", name="row_kept")
        return result["name"], result["ok"]
    first, *rest = items()
    assert row(state()) == ("row_kept", True)
    assert row(final(completed(first), *rest)) == ("row_kept", True)
    advanced = {TOKEN_COLUMN: token_map(completed=token(2, 11.0), completionDate=token(1, 11.0))}
    assert row(final(reminder("i1", "First", notes="one", extra=advanced), *rest)) == ("row_kept", True)
    noted = {TOKEN_COLUMN: token_map(notesDocument=token(2, 11.0))}
    assert row(final(reminder("i1", "First", notes="one", extra=noted), *rest)) == ("row_kept", False)
    assert row(final(completed(first, ZFLAGGED=1), *rest)) == ("row_kept", False)
    done = completed(first)
    assert row(state(collected([done, *rest]), collected([done, *rest]))) == ("row_kept", False)
    assert row(state(collected([first, *rest]), collected([done, *rest]))) == ("row_kept", False)
    assert row(final(*rest)) == ("unreadable", False)
