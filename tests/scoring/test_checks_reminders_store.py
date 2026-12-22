"""The reminder store: strict reading, the initial-state condition, lists and files preserved."""
import copy

import pytest

from duplexcua.scoring.checks.reminders_store import (committed, inventory, is_number, strictly_equal, workspace_guarded)
from tests.scoring.reminders_support import (GUARD, SECTION, WORKSPACE, collected, files, items, lists, outcomes,
                                             reminder, run, state)

DECLARED = {"lists": ["Alpha", "Beta"],
            "initial": [{"name": "First", "list": "Alpha"}, {"name": "Second", "list": "Alpha"},
                        {"name": "Third", "list": "Beta"}],
            "native_fields": {"First": {"notes": "one", "completed": False}, "Second": {"priority": 5},
                              "Third": {"due": None}},
            "absent_titles": ["Fourth"], "workspace": WORKSPACE}
PARAMS = {"initial": DECLARED, **GUARD}
EVIDENCE = {"checks": [{"name": "initial_valid", "condition": "initial_valid"},
                       {"name": "terminal_committed", "condition": "reminders_committed"}],
            "initial_conditions": ["reminders_store_as_declared"], **PARAMS}


def edited(edit, **kwargs):
    side = collected(**kwargs)
    edit(side[SECTION])
    return side


def test_strict_equality_keeps_json_types_apart():
    assert strictly_equal({"a": [1, None, "x"]}, {"a": [1, None, "x"]})
    assert not strictly_equal(1, True) and not strictly_equal(1, 1.0) and not strictly_equal(0, None)
    assert not strictly_equal({"a": [1]}, {"a": [True]}) and not strictly_equal([1], [1, 1])
    assert not strictly_equal({"a": 1}, {"b": 1})


def test_numbers_are_finite_and_never_booleans():
    assert is_number(0) and is_number(-2.5)
    assert not is_number(True) and not is_number("1") and not is_number(float("inf")) and not is_number(None)
    with pytest.raises(OverflowError):
        is_number(10 ** 400)


def test_committed_needs_a_section_without_pending_dialogs():
    assert committed({}) and committed({"uncommitted_dialogs": []})
    assert not committed({"uncommitted_dialogs": ["Save?"]}) and not committed({"terminal_unavailable": True})
    assert not committed(None) and not committed({"uncommitted_dialogs": None})


def test_inventory_keys_lists_and_items_by_id():
    store = inventory(collected(), SECTION)
    assert sorted(store.lists) == ["L1", "L2"] and sorted(store.items) == ["i1", "i2", "i3"]


@pytest.mark.parametrize("edit", [
    lambda d: d.update(running=False),
    lambda d: d.update(windows=[]),
    lambda d: d.update(uncommitted_dialogs=["Save?"]),
    lambda d: d["native"].update(complete=False),
    lambda d: d["native"].update(query="open-only"),
    lambda d: d["native"].update(items={}),
    lambda d: d["native"]["items"].append("x"),
    lambda d: d["native"]["items"][0].update(id=""),
    lambda d: d["native"]["items"].append(d["native"]["items"][0]),
    lambda d: d["native"]["calendars"][0].update(name=""),
    lambda d: d["native"]["calendars"][1].update(name="Alpha"),
    lambda d: d["native"]["calendars"][0].update(writable=1),
    lambda d: d["native"]["items"][0].pop("url"),
    lambda d: d["native"]["items"][0].update(calendar="L9"),
    lambda d: d["native"]["items"][0].update(notes=None),
    lambda d: d["native"]["items"][0].update(url=5),
    lambda d: d["native"]["items"][0].update(priority=1.0),
    lambda d: d["native"]["items"][0].update(start="soon"),
    lambda d: d["native"]["items"][0].update(completion=True),
    lambda d: d["native"]["items"][0].update(due={"year": 2030, "month": 1, "day": 2}),
    lambda d: d["native"]["items"][0].update(due=dict.fromkeys(("year", "month", "day", "hour", "minute", "second"))),
    lambda d: d["native"]["items"][0].update(extra=[]),
    lambda d: d["native"]["items"][0]["extra"].pop("ZCOMPLETED"),
    lambda d: d["native"]["items"][0]["extra"].update(ZCOMPLETED=1),
    lambda d: d["native"]["items"][0]["extra"].update(ZCOMPLETIONDATE=4.0),
    lambda d: d.update(files=[]),
    lambda d: d["files"].update({"/x": "file"}),
    lambda d: d.pop("native"),
])
def test_inventory_rejects_a_store_that_is_not_well_formed(edit):
    with pytest.raises((KeyError, TypeError, ValueError)):
        inventory(edited(edit), SECTION)


def test_inventory_needs_a_successful_collection():
    for flags in ({"collect_ok": False}, {"collect_errors": ["x"]}, {"collect_errors": None}):
        with pytest.raises(ValueError):
            inventory({**collected(), **flags}, SECTION)
    with pytest.raises(KeyError):
        inventory({SECTION: collected()[SECTION]}, SECTION)


def test_inventory_accepts_a_full_due_date_and_a_completed_item():
    due = {"year": 2030, "month": 1, "day": 2, "hour": None, "minute": 5, "second": None}
    done = reminder("i9", "Done", completed=True, completion=7.5, extra={"ZCOMPLETED": 1, "ZCOMPLETIONDATE": 7.5})
    assert len(inventory(collected([reminder("i1", "First", due=due), done]), SECTION).items) == 2


def test_workspace_holds_its_guard_and_nothing_else():
    assert workspace_guarded(files(), PARAMS)
    assert not workspace_guarded({**files(), WORKSPACE + "/more.txt": {"type": "file"}}, PARAMS)
    assert not workspace_guarded({**files(), WORKSPACE + "/seal.bin": {"type": "file", "sha256": "other"}}, PARAMS)
    assert not workspace_guarded({**files(), WORKSPACE: {"type": "file"}}, PARAMS)
    assert not workspace_guarded({k: v for k, v in files().items() if k != WORKSPACE}, PARAMS)
    assert workspace_guarded({**files(), WORKSPACE + "-other/x": {"type": "file"}}, PARAMS)
    with pytest.raises(KeyError):
        workspace_guarded({**files(), WORKSPACE: {}}, PARAMS)


def evidence(st):
    return outcomes("evidence.conditions", st, **EVIDENCE)


def test_declared_store_is_a_valid_initial_state():
    assert evidence(state()) == {"initial_valid": True, "terminal_committed": True}


@pytest.mark.parametrize("initial", [
    collected(list_rows=[{**lists()[0], "source": "cloud"}, lists()[1]]),
    collected(list_rows=[{**lists()[0], "source_type": 1}, lists()[1]]),
    collected(list_rows=[{**lists()[0], "writable": False}, lists()[1]]),
    collected(list_rows=[lists()[0], {**lists()[1], "name": "Gamma"}]),
    collected(items()[:2]),
    collected(items() + [reminder("i4", "First", "L2")]),
    collected(items() + [reminder("i4", "Stray")]),
    collected(items() + [reminder("i4", "Fourth", "L2")]),
    collected([reminder("i1", "First", "L2", notes="one"), *items()[1:]]),
    collected([reminder("i1", "First", notes="two"), *items()[1:]]),
    collected([items()[0], reminder("i2", "Second", priority=5.0), items()[2]]),
    collected(file_rows={**files(), WORKSPACE + "/seal.bin": {"type": "file", "sha256": "other"}}),
    collected(file_rows={**files(), WORKSPACE + "/new.txt": {"type": "file", "sha256": "x"}}),
    collected(running=False),
    {**collected(), "collect_ok": False},
    {},
    None,
])
def test_initial_state_that_differs_from_the_declaration_is_not_valid(initial):
    st = state()
    st["initial"] = copy.deepcopy(initial)
    assert evidence(st)["initial_valid"] is False


def test_an_item_outside_the_declared_lists_does_not_matter():
    third = {"id": "L3", "name": "Gamma", "source": "cloud", "source_type": 2, "writable": False}
    initial = collected(items() + [reminder("i4", "Stray", "L3")], lists() + [third])
    assert evidence(state(initial=initial))["initial_valid"]


def test_declaration_naming_an_unknown_list_or_field_table_is_not_valid():
    for declared in ({**DECLARED, "lists": ["Alpha"]}, {**DECLARED, "native_fields": {}}):
        assert outcomes("evidence.conditions", state(), **{**EVIDENCE, "initial": declared})["initial_valid"] is False


def test_pending_dialog_in_the_final_state_is_uncommitted():
    pending = state(collected(uncommitted_dialogs=["Save?"]))
    assert evidence(pending) == {"initial_valid": True, "terminal_committed": False}
    assert evidence(state(collected(terminal_unavailable=True)))["terminal_committed"] is False
    st = state()
    st[SECTION] = None
    assert evidence(st)["terminal_committed"] is False


def preserved(st):
    return outcomes("reminders.lists_and_files_preserved", st, **PARAMS)


def test_unchanged_lists_and_files_are_preserved():
    resaved = {**files(), "/elsewhere/a.txt": {"type": "file", "sha256": "aa", "ino": 77}}
    final = collected(items()[:1], file_rows=resaved)
    assert preserved(state(final)) == {"calendars_preserved": True, "files_preserved": True}


def test_a_changed_added_or_removed_list_is_not_preserved():
    for rows in ([{**lists()[0], "name": "Renamed"}, lists()[1]], lists()[:1] + [{**lists()[1], "writable": False}],
                 lists() + [{**lists()[0], "id": "L3", "name": "Gamma"}]):
        assert preserved(state(collected(list_rows=rows)))["calendars_preserved"] is False
    assert preserved(state(collected(items()[:2], lists()[:1])))["calendars_preserved"] is False


@pytest.mark.parametrize("file_rows", [
    {**files(), "/elsewhere/a.txt": {"type": "file", "sha256": "bb", "ino": 2}},
    {**files(), "/elsewhere/new.txt": {"type": "file", "sha256": "cc"}},
    {k: v for k, v in files().items() if k != "/elsewhere/a.txt"},
    {**files(), WORKSPACE + "/seal.bin": {"type": "file", "sha256": "other", "ino": 1}},
])
def test_changed_added_or_removed_files_are_not_preserved(file_rows):
    assert preserved(state(collected(file_rows=file_rows))) == {"calendars_preserved": True, "files_preserved": False}


def test_a_workspace_that_was_never_guarded_is_not_preserved():
    rows = {**files(), WORKSPACE + "/more.txt": {"type": "file", "sha256": "x"}}
    assert preserved(state(collected(file_rows=rows), collected(file_rows=rows)))["files_preserved"] is False


def test_unreadable_store_or_workspace_is_an_error():
    params = {"on_error": "unreadable", **PARAMS}
    broken = state(collected(running=False))
    assert [c["name"] for c in run("reminders.lists_and_files_preserved", broken, **params)] == ["unreadable"]
    untyped = {**files(), WORKSPACE: {"mode": 493}}
    st = state(collected(file_rows=untyped), collected(file_rows=untyped))
    checks = run("reminders.lists_and_files_preserved", st, **params)
    assert [c["name"] for c in checks] == ["calendars_preserved", "unreadable"]
    with pytest.raises(KeyError):
        run("reminders.lists_and_files_preserved", {k: v for k, v in state().items() if k != "initial"}, **PARAMS)
