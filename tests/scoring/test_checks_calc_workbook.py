"""Workbook, sheet, header and frozen-pane checks."""
import pytest

from tests.scoring.calc_support import document, holds, named, run, sheet, state, text

SHEETS = ["Keep", "Stock"]


def test_open_workbook_with_exact_sheets():
    assert run("calc.workbook", state(), sheets=SHEETS) == [
        ("uno_observed", True), ("workbook_open", True), ("sheets_exact", True)]


def test_closed_workbook_stops_after_two_checks():
    assert run("calc.workbook", state(url="file:///work/Other.ods"), sheets=SHEETS) == [
        ("uno_observed", True), ("workbook_open", False)]
    assert run("calc.workbook", {}, sheets=SHEETS) == [("uno_observed", False), ("workbook_open", False)]


def test_sheet_list_must_match():
    st = state()
    document(st)["sheets"].append(sheet("Extra", []))
    assert run("calc.workbook", st, sheets=SHEETS)[2] == ("sheets_exact", False)
    st = state()
    named(st, "Keep")["name"] = "keep"
    assert run("calc.workbook", st, sheets=SHEETS)[2] == ("sheets_exact", False)


def test_one_new_sheet_in_the_name_tier():
    def exact(*added):
        st = state()
        document(st)["sheets"].extend(sheet(name, []) for name in added)
        return run("calc.workbook", st, sheets=SHEETS, new_sheet="Yearly Report")[2][1]
    assert exact("Yearly Report") and exact("yearly-report")
    assert not exact() and not exact("Report") and not exact("Yearly Report", "yearly report")
    assert not exact("Yearly Report", "Extra")


def test_unreadable_office_report_and_sheets_are_errors():
    with pytest.raises(AttributeError):
        run("calc.workbook", {"uno": [1]}, sheets=SHEETS)
    st = state()
    del document(st)["sheets"][0]["name"]
    with pytest.raises(KeyError):
        run("calc.workbook", st, sheets=SHEETS)


def test_sheet_exists():
    st = state()
    assert holds("calc.sheet_exists", st, sheet="Stock", name="stock_there")
    assert run("calc.sheet_exists", st, sheet="Missing", name="there") == [("there", False)]
    assert holds("calc.sheet_exists", st, new_sheet="keep", name="there")
    assert run("calc.sheet_exists", state(url=""), sheet="Stock", name="there") == []


def test_sheet_exists_reads_the_initial_sheets_too():
    st = state()
    document(st["initial"])["sheets"] = ["broken"]
    with pytest.raises(AttributeError):
        run("calc.sheet_exists", st, sheet="Missing", name="there")
    assert holds("calc.sheet_exists", st, new_sheet="Stock", name="there")


def test_header_row():
    headers = ["Name", "Kind", "Count", "Price"]
    assert run("calc.header_row", state(), sheet="Stock", headers=headers) == [("header_row_intact", True)]
    st = state()
    named(st, "Stock")["rows"][0][1] = text("kind")
    assert not holds("calc.header_row", st, sheet="Stock", headers=headers)
    st = state()
    named(st, "Stock")["rows"][0].pop()
    assert not holds("calc.header_row", st, sheet="Stock", headers=headers)
    assert run("calc.header_row", state(), sheet="Missing", headers=headers) == []
    assert run("calc.header_row", state(url=""), sheet="Stock", headers=headers) == []
    st = state()
    del named(st, "Stock")["rows"][0][0]["string"]
    with pytest.raises(KeyError):
        run("calc.header_row", st, sheet="Stock", headers=headers)


def frozen(sheet_view, document_view=None, rows=1, columns=0):
    st = state()
    named(st, "Stock")["freeze"] = sheet_view
    document(st)["freeze"] = document_view
    return holds("calc.frozen_panes", st, sheet="Stock", rows=rows, columns=columns, name="frozen")


def test_frozen_panes_of_the_sheet():
    assert frozen({"has_frozen_panes": True, "frozen_rows": 1, "frozen_columns": 0})
    assert not frozen({"has_frozen_panes": True, "frozen_rows": 2, "frozen_columns": 0})
    assert not frozen({"has_frozen_panes": True, "frozen_rows": 1, "frozen_columns": 1})
    assert not frozen({"has_frozen_panes": False, "frozen_rows": 1, "frozen_columns": 0})
    assert not frozen({"has_frozen_panes": 1, "frozen_rows": 1, "frozen_columns": 0})
    assert frozen({"has_frozen_panes": True, "frozen_rows": 0, "frozen_columns": 2}, rows=0, columns=2)


def test_frozen_panes_fall_back_to_split_positions_and_to_the_document():
    assert frozen({"has_frozen_panes": True, "split_row": 1, "split_column": 0})
    assert not frozen({"has_frozen_panes": True, "frozen_rows": None, "split_row": 1, "frozen_columns": 0})
    assert frozen(None, {"has_frozen_panes": True, "frozen_rows": 1, "frozen_columns": 0})
    assert not frozen(None, None)
    assert not frozen({"has_frozen_panes": True, "frozen_rows": 3, "frozen_columns": 0},
                      {"has_frozen_panes": True, "frozen_rows": 1, "frozen_columns": 0})


def test_frozen_panes_need_the_sheet_and_a_readable_view():
    assert run("calc.frozen_panes", state(), sheet="Missing", rows=1, columns=0, name="frozen") == []
    assert run("calc.frozen_panes", state(url=""), sheet="Stock", rows=1, columns=0, name="frozen") == []
    st = state()
    named(st, "Stock")["freeze"] = "yes"
    with pytest.raises(AttributeError):
        run("calc.frozen_panes", st, sheet="Stock", rows=1, columns=0, name="frozen")
