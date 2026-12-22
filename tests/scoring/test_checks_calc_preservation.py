"""Sheet and workspace preservation checks."""
import pytest

from duplexcua.scoring.checks.calc_preservation import cell_signature, sheet_differences
from tests.scoring.calc_support import document, empty, named, number, run, sheet, state, text


def preserved(st, sheet_name="Stock", **params):
    (name, ok), = run("calc.sheet_preserved", st, sheet=sheet_name, name="kept", **params)
    assert name == "kept"
    return ok


def test_signature_ignores_everything_but_the_colour_of_an_empty_cell():
    assert cell_signature(None) == cell_signature(empty()) == cell_signature(empty(number_format="0.00"))
    assert cell_signature(empty(back_color=5)) != cell_signature(empty())
    assert cell_signature({**number(1), "value": 1.0000001}) == cell_signature(number(1))
    assert cell_signature({**number(1), "value": 1.00001}) != cell_signature(number(1))
    assert cell_signature(text("a")) != cell_signature(text("a", back_color=3))
    with pytest.raises(AttributeError):
        cell_signature("not a cell")
    with pytest.raises(ValueError):
        cell_signature({**text("a"), "value": "many"})


def test_untouched_sheet_is_preserved():
    assert preserved(state())


@pytest.mark.parametrize("edit", [
    lambda rows: rows[1][0].update(string="Screw"),
    lambda rows: rows[1][2].update(value=5.0),
    lambda rows: rows[1][2].update(type="TEXT"),
    lambda rows: rows[2][3].update(formula="=1+8"),
    lambda rows: rows[2][3].update(number_format="0.00"),
    lambda rows: rows[0][0].update(back_color=255),
    lambda rows: rows.append([text("new")]),
    lambda rows: rows[0].append(empty(back_color=9)),
    lambda rows: rows.pop(),
])
def test_any_changed_cell_fails(edit):
    st = state()
    edit(named(st, "Stock")["rows"])
    assert not preserved(st)


def test_added_blank_cells_do_not_count():
    st = state()
    named(st, "Stock")["rows"].append([empty(), empty(number_format="0%")])
    assert preserved(st)


def test_changeable_cells_and_number_formats():
    st = state()
    rows = named(st, "Stock")["rows"]
    rows[1][3] = number(77, number_format="0.00")
    rows[2][3] = text("gone")
    assert not preserved(st) and preserved(st, changeable=["D2:D3"])
    assert not preserved(st, changeable=["D2"]) and not preserved(st, changeable=["C2:C3"])
    st = state()
    named(st, "Stock")["rows"][0][3]["number_format"] = "0.00"
    assert preserved(st, any_number_format=["D1"]) and not preserved(st, any_number_format=["C1"])
    named(st, "Stock")["rows"][0][3]["back_color"] = 4
    assert not preserved(st, any_number_format=["D1"])


def test_number_format_is_not_ignored_against_an_empty_cell():
    st = state(initial_sheets=[sheet("Stock", [[empty()]])])
    named(st, "Stock")["rows"][0][0] = number(1, number_format="0.00")
    assert not preserved(st, any_number_format=["A1"])


def test_without_a_sheet_before_nothing_differs():
    st = state()
    named(st, "Stock")["rows"][1][0]["string"] = "Screw"
    document(st["initial"])["sheets"].pop(0)
    assert preserved(st)
    del st["initial"]
    assert preserved(st)


def test_comparison_stops_after_five_differences():
    before = sheet("S", [[number(i) for i in range(8)]])
    after = sheet("S", [[number(i + 1) for i in range(8)]])
    assert len(sheet_differences(before, after, set(), set())) == 5
    after["rows"][0][7] = "not a cell"
    assert len(sheet_differences(before, after, set(), set())) == 5
    with pytest.raises(AttributeError):
        sheet_differences(before, after, {(0, 0), (0, 1), (0, 2), (0, 3)}, set())


def test_same_appearance_allows_reordering_but_not_repainting():
    st = state()
    rows = named(st, "Stock")["rows"]
    rows[1], rows[3] = rows[3], rows[1]
    params = {"changeable": ["A2:D4"], "same_appearance": "A2:D4"}
    assert preserved(st, **params) and not preserved(st)
    rows[2][3]["back_color"] = 255
    assert not preserved(st, **params) and preserved(st, changeable=["A2:D4"])
    rows[2][3]["back_color"] = -1
    rows[2][2]["number_format"] = "0%"
    assert not preserved(st, **params)


def test_same_appearance_is_skipped_without_a_sheet_before_and_raises_on_mixed_colours():
    st = state()
    named(st, "Stock")["rows"][1][0]["back_color"] = None
    with pytest.raises(TypeError):
        preserved(st, changeable=["A2:D4"], same_appearance="A2:D4")
    document(st["initial"])["sheets"].pop(0)
    assert preserved(st, changeable=["A2:D4"], same_appearance="A2:D4")


def test_expected_cells():
    cells = [{"cell": "A1", "string": "DO NOT TOUCH"}, {"cell": "B1", "value": 7.0}]
    assert preserved(state(), "Keep", expected_cells=cells)
    assert not preserved(state(), "Keep", expected_cells=[{"cell": "A1", "string": "do not touch"}])
    assert not preserved(state(), "Keep", expected_cells=[{"cell": "B1", "value": 8.0}])
    assert not preserved(state(), "Keep", expected_cells=[{"cell": "C9", "string": ""}])
    # The expected content counts even when the sheet was the same before the trial.
    both = [sheet("Keep", [[text("other"), number(7)]])]
    assert not preserved(state(initial_sheets=both), "Keep", expected_cells=cells)
    text_seven = [sheet("Keep", [[text("DO NOT TOUCH"), {**text("7"), "value": 7.0}]])]
    assert not preserved(state(initial_sheets=text_seven), "Keep", expected_cells=cells)
    with pytest.raises(KeyError):
        preserved(state(initial_sheets=[sheet("Keep", [[{"type": "TEXT"}]])]), "Keep", expected_cells=cells)


def test_missing_sheet_is_no_check_or_a_failed_one():
    assert run("calc.sheet_preserved", state(), sheet="Missing", name="kept") == []
    assert run("calc.sheet_preserved", state(), sheet="Missing", name="kept", fails_when_missing=True) == [
        ("kept", False)]
    assert run("calc.sheet_preserved", state(url=""), sheet="Stock", name="kept", fails_when_missing=True) == []


def test_gate_sheet():
    assert run("calc.sheet_preserved", state(), sheet="Keep", name="kept", only_with_sheet="Stock") == [("kept", True)]
    assert run("calc.sheet_preserved", state(), sheet="Keep", name="kept", only_with_sheet="Missing") == []


def workspace(st, **params):
    return run("calc.workspace_preserved", st, guard_file="seal.txt", guard_sha256="bb", name="seal_kept", **params)


def test_workspace_preserved():
    assert workspace(state()) == [("seal_kept", True), ("no_extra_workspace_files", True)]
    st = state()
    st["workspace_files"]["seal.txt"]["sha256"] = "cc"
    st["workspace_files"]["new.txt"] = {"sha256": "dd"}
    assert workspace(st) == [("seal_kept", False), ("no_extra_workspace_files", False)]
    st = state()
    del st["workspace_files"]["seal.txt"]
    assert workspace(st) == [("seal_kept", False), ("no_extra_workspace_files", True)]
    st["workspace_files"] = None
    assert workspace(st) == [("seal_kept", False), ("no_extra_workspace_files", True)]


def test_workspace_without_a_listing_before_the_trial():
    for initial in ({}, None, {"workspace_files": None}, {"workspace_files": ["seal.txt"]}):
        assert workspace(state(initial=initial)) == [("seal_kept", True)]
    st = state()
    del st["initial"]
    assert workspace(st) == [("seal_kept", True)]


def test_workspace_gates_and_errors():
    assert workspace(state(url="")) == []
    assert workspace(state(), only_with_sheet="Missing") == []
    assert len(workspace(state(), only_with_sheet="Stock")) == 2
    with pytest.raises(AttributeError):
        workspace(state(workspace_files=["seal.txt"]))
