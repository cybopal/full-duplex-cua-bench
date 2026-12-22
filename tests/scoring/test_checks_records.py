"""Record checks and the record conditions of the initial state."""
import pytest

from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
INITIAL = {"items": [{"title": "A", "text": "A\n1", "folder": "F"}, {"title": "B", "text": "B", "folder": "F"}],
           "groups": [{"name": "F"}], "cities": ["Rome"]}
CHANGES = [{"collection": "items", "key": "title", "value": "A", "set": {"text": "A\n2"}},
           {"collection": "cities", "add": "Oslo"}]
COLLECTIONS = ["items", "groups", "cities", "alarms"]


def section(**edit):
    data = {"complete": True, "running": True, "windows": ["w"],
            "items": [{"title": "A", "text": "A\n1", "folder": "F", "pinned": False}, {"title": "B", "text": "B", "folder": "F"}],
            "groups": [{"name": "F"}], "cities": ["Rome"]}
    data.update(edit)
    return data


def state(final, initial=None):
    return {"collect_ok": True, "collect_errors": [], "app": final,
            "initial": {"collect_ok": True, "collect_errors": [], "app": section() if initial is None else initial}}


def run(fn, st, on_error=None, **params):
    entry = {"fn": fn, "params": {"section": "app", **params}}
    if on_error:
        entry["on_error"] = on_error
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", st, [entry], "")["checks"]]


def initial_valid(before, *conditions, **params):
    checks = [{"name": "initial_valid", "condition": "initial_valid"}]
    return run("evidence.conditions", state(section(), before), checks=checks, initial_conditions=list(conditions),
               **params)[0][1]


def after(final, **params):
    params.setdefault("changes", CHANGES)
    return run("records.after_changes", state(final), collections=COLLECTIONS, text_tiers={}, **params)


def done(**edit):
    return section(**{"items": [{"title": "A", "text": "A\n2", "folder": "F", "pinned": False},
                                {"title": "B", "text": "B", "folder": "F"}], "cities": ["Rome", "Oslo"], **edit})


def test_after_changes_names_one_check_per_present_collection():
    assert after(done()) == [("full_items_and_non_targets", True), ("full_groups_and_non_targets", True),
                             ("full_cities_and_non_targets", True)]
    assert after(section()) == [("full_items_and_non_targets", False), ("full_groups_and_non_targets", True),
                                ("full_cities_and_non_targets", False)]


def test_after_changes_notices_other_edits_and_missing_collections():
    assert dict(after(done(groups=[{"name": "F"}, {"name": "X"}])))["full_groups_and_non_targets"] is False
    final = done()
    del final["groups"]
    assert dict(after(final))["full_groups_and_non_targets"] is False


def test_a_collection_only_a_change_names_is_checked():
    changes = [{"collection": "alarms", "add": {"label": "L"}}]
    assert after(section(alarms=[{"label": "L"}]), changes=changes)[-1] == ("full_alarms_and_non_targets", True)
    assert after(section(), changes=changes)[-1] == ("full_alarms_and_non_targets", False)


def test_a_collection_that_is_not_a_list_is_compared_as_a_value():
    st = state(section(other={"a": [1]}), section(other={"a": [1]}))
    assert run("records.after_changes", st, collections=["other"], changes=[], text_tiers={}) == [("full_other_and_non_targets", True)]
    st["app"]["other"] = {"a": [2]}
    assert run("records.after_changes", st, collections=["other"], changes=[], text_tiers={}) == [("full_other_and_non_targets", False)]


def test_unapplicable_change_is_an_error_before_any_check():
    changes = [{"collection": "items", "key": "title", "value": "missing", "set": {"text": "x"}}]
    assert after(done(), changes=changes, on_error="required_evidence") == [("required_evidence", False)]
    with pytest.raises(ValueError):
        after(done(), changes=changes)


def test_required_collections_must_be_lists_and_exist_initially():
    params = {"collections": ["cities"], "collections_required": True, "changes": [CHANGES[1]], "text_tiers": {}}
    assert run("records.after_changes", state(done()), **params) == [("full_cities_and_non_targets", True)]
    assert run("records.after_changes", state(done(cities=None)), **params) == [("full_cities_and_non_targets", False)]
    initial = section()
    del initial["cities"]
    assert run("records.after_changes", state(section(cities=["Oslo"]), initial), **params) == [("full_cities_and_non_targets", True)]
    with pytest.raises(KeyError):
        run("records.after_changes", state(done(alarms=[]), initial), **{**params, "collections": ["cities", "alarms"]})


def test_app_assigned_ids_and_unordered_titles_are_options():
    initial = section(items=[{"name": "P", "id": 1}], groups=[{"name": "G", "id": 2, "members": [1]}])
    changes = [{"collection": "groups", "add": {"name": "H", "members": ["P"]}}]
    final = section(items=[{"name": "P", "id": 1}], groups=[{"name": "G", "id": 2, "members": [1]}, {"name": "H", "id": 3, "members": [1]}])
    params = {"collections": ["items", "groups"], "changes": changes, "text_tiers": {}}
    assert dict(run("records.after_changes", state(final, initial), **params))["full_groups_and_non_targets"] is False
    assert dict(run("records.after_changes", state(final, initial), app_assigned_ids=True, **params))["full_groups_and_non_targets"] is True
    shuffled = state(section(items=[{"title": "A", "text": "A\nb\na"}]), section(items=[{"title": "A", "text": "A\na\nb"}]))
    params = {"collections": ["items"], "changes": [], "text_tiers": {}}
    assert run("records.after_changes", shuffled, **params) == [("full_items_and_non_targets", False)]
    assert run("records.after_changes", shuffled, unordered_text_titles=["A"], **params) == [("full_items_and_non_targets", True)]


def test_after_changes_reads_normalised_texts():
    initial = section(items=[{"title": "A", "text": "A\n\n1"}])
    final = section(items=[{"title": "A", "text": "A\n\n1\nx"}])
    changes = [{"collection": "items", "key": "title", "value": "A", "set": {"text": "A\n1\nx"}}]
    params = {"collections": ["items"], "changes": changes, "text_tiers": {}}
    assert run("records.after_changes", state(final, initial), **params) == [("full_items_and_non_targets", False)]
    assert run("records.after_changes", state(final, initial), title_blank_line_ignored=True, **params) == [("full_items_and_non_targets", True)]


def test_value_preserved():
    st = state(section(other={"t": 1}), section(other={"t": 1}))
    assert run("records.value_preserved", st, key="other", name="timers_kept") == [("timers_kept", True)]
    st["app"]["other"] = {"t": 2}
    assert run("records.value_preserved", st, key="other", name="timers_kept") == [("timers_kept", False)]
    with pytest.raises(KeyError):
        run("records.value_preserved", state(section()), key="other", name="timers_kept")


def test_records_evidence_raises_on_unreadable_records_before_any_check():
    checks = [{"name": "done", "condition": "collected"}]
    readable = state(section())
    assert run("records.evidence", readable, checks=checks, title_blank_line_ignored=True) == [("done", True)]
    for broken in (state(section(items=[{"title": "A"}])), state(section(), section(items=[{"title": "A", "text": 1}]))):
        assert run("records.evidence", broken, checks=checks, title_blank_line_ignored=True,
                   on_error="required_evidence") == [("required_evidence", False)]
        assert run("evidence.conditions", broken, checks=checks, title_blank_line_ignored=True) == [("done", True)]


def test_initial_records_condition():
    assert initial_valid(section(), "initial_records", initial=INITIAL)
    assert not initial_valid(section(cities=["Rome", "Rome"]), "initial_records", initial=INITIAL)
    assert not initial_valid(section(cities=None), "initial_records", initial=INITIAL)
    changed = section()
    changed["items"][1]["folder"] = "G"
    assert not initial_valid(changed, "initial_records", initial=INITIAL)
    doubled = section()
    doubled["items"].append({"title": "B"})
    assert not initial_valid(doubled, "initial_records", initial=INITIAL)
    assert not initial_valid(section(), "initial_records", initial={"items": [{"text": "no identity"}]})
    assert not initial_valid(section(items=[None]), "initial_records", initial=INITIAL)


def test_initial_records_members_and_cards():
    initial = section(items=[{"name": "P", "id": 1, "card": [["TEL", [["TYPE", "pref"], ["TYPE", "WORK"]], "1"]]}],
                      groups=[{"name": "G", "members": [1]}])
    declared = {"items": [{"name": "P", "card": [["TEL", [["TYPE", "WORK"]], "1"]]}], "groups": [{"name": "G", "members": ["P"]}]}
    assert initial_valid(initial, "initial_records", initial=declared, app_assigned_ids=True)
    assert not initial_valid(initial, "initial_records", initial=declared)
    declared["items"][0]["card"][0][2] = "2"
    assert not initial_valid(initial, "initial_records", initial=declared, app_assigned_ids=True)


def test_new_records_absent_condition():
    changes = [{"collection": "items", "add": {"title": "C"}}, {"collection": "cities", "add": "Oslo"}, CHANGES[0]]
    assert initial_valid(section(), "new_records_absent", changes=changes)
    assert not initial_valid(section(cities=["Oslo"]), "new_records_absent", changes=changes)
    assert not initial_valid(section(items=[{"title": "C"}]), "new_records_absent", changes=changes)
    assert not initial_valid(section(), "new_records_absent", changes=[{"collection": "items", "add": {"text": "x"}}])


def test_labelled_record_conditions():
    declared = {"alarms": [{"label": "L", "days": ["Mon", "Tue"]}], "cities": ["Rome"], "other": {"t": 1}}
    initial = section(alarms=[{"label": "L", "days": ["Tue", "Mon"]}, None], other={"t": 1})
    params = {"initial": declared, "collections": ["cities", "alarms"]}
    assert initial_valid(initial, "labelled_records", **params)
    assert not initial_valid(section(alarms=[{"label": "L", "days": ["Mon", "Tue"], "extra": 1}]), "labelled_records", **params)
    assert not initial_valid(section(alarms={}), "labelled_records", **params)
    assert initial_valid(initial, "initial_values", initial=declared, initial_values=["other"])
    assert not initial_valid(section(other={"t": 2}), "initial_values", initial=declared, initial_values=["other"])
    adds = [{"collection": "alarms", "add": {"label": "New"}}, {"collection": "cities", "add": "Oslo"}]
    assert initial_valid(initial, "labelled_records_absent", changes=adds)
    assert not initial_valid(section(alarms=[{"label": "New"}]), "labelled_records_absent", changes=adds)
    assert not initial_valid(section(cities=["Oslo"]), "labelled_records_absent", changes=adds)
