"""Addresses, documents, sheets and cells of a spreadsheet state."""
import pytest

from duplexcua.scoring.checks import calc_model as model
from tests.scoring.calc_support import BOOK, WORKBOOK, document, empty, sheet, state, text


def test_addresses_are_zero_based_positions():
    assert model.cell_position("A1") == (0, 0) and model.cell_position("D2") == (1, 3)
    assert model.cell_position("AA10") == (9, 26)
    assert model.range_bounds("A2:D101") == (1, 0, 100, 3) and model.range_bounds("C3") == (2, 2, 2, 2)
    assert model.range_positions(["A1:B2", "D4"]) == {(0, 0), (0, 1), (1, 0), (1, 1), (3, 3)}
    assert model.range_positions([]) == set()


@pytest.mark.parametrize("bad", ["", "a1", "A0", "1A", "A1:", "B2:A1", "A-1"])
def test_malformed_addresses_are_errors(bad):
    with pytest.raises(ValueError):
        model.range_bounds(bad)


def test_document_is_found_by_path_or_by_file_name():
    st = state()
    assert model.document_at(st, BOOK) is document(st)
    assert model.document_at(st, "Stock.ods") is document(st)
    assert model.document_at(st, "/other/Stock.ods") is None and model.document_at(st, "stock.ods") is None
    assert model.document_at({}, BOOK) is None and model.document_at({"uno": None}, BOOK) is None
    unsaved = state(url="")
    assert model.document_at(unsaved, BOOK) is None and model.document_at(unsaved, "Stock.ods") is None
    with pytest.raises(AttributeError):
        model.document_at({"uno": {"documents": [{"url": 5}]}}, BOOK)


def test_workbook_prefers_the_path_and_reads_the_initial_state():
    st = state()
    book = model.workbook(st, WORKBOOK)
    assert book.document is document(st) and book.initial is document(st["initial"])
    assert model.workbook(st, {"workbook": "Stock.ods", "workbook_path": ""}).document is document(st)
    assert model.workbook(st, {"workbook": "Other.ods"}).document is None
    assert model.workbook({**st, "initial": None}, WORKBOOK).initial is None
    with pytest.raises(KeyError):
        model.workbook(st, {})


def test_sheets_by_exact_name_and_new_sheets_by_name_tier():
    doc = {"sheets": [sheet("Stock", []), sheet("yearly report", []), sheet("Stock", [[1]])]}
    assert model.find_sheet(doc, "Stock") is doc["sheets"][0] and model.find_sheet(doc, "stock") is None
    assert model.find_sheet({}, "Stock") is None
    assert model.added_sheet(doc, "Yearly Report") is doc["sheets"][1]
    assert model.added_sheet(doc, "Stock") is None and model.added_sheet(doc, "Summary") is None
    assert model.sheet_index(doc, doc["sheets"][2]) == 2 and model.sheet_index(doc, None, -1) == -1


def test_sheet_pair_and_gate():
    st = state()
    book = model.workbook(st, WORKBOOK)
    after, before = book.sheet_pair("Stock")
    assert after is document(st)["sheets"][0] and before is document(st["initial"])["sheets"][0]
    assert book.sheets({"sheet": "Missing"}) == (None, None)
    assert book.sheets({"new_sheet": "keep"}) == (document(st)["sheets"][1], None)
    assert book.readable({}) and book.readable({"only_with_sheet": "Keep"})
    assert not book.readable({"only_with_sheet": "Missing"})
    assert not model.workbook(st, {"workbook": "Other.ods"}).readable({})
    assert model.workbook({**st, "initial": {}}, WORKBOOK).sheet_pair("Stock")[1] is None


def test_cells_outside_the_grid_and_blank_cells():
    grid = sheet("S", [[text("a")], []])
    assert model.cell(grid, 0, 0)["string"] == "a"
    assert model.cell(grid, 0, 1) is None and model.cell(grid, 1, 0) is None and model.cell(grid, 5, 0) is None
    assert model.cell({}, 0, 0) is None and model.cell(grid, -1, 0) is None
    assert model.is_blank(None) and model.is_blank(empty()) and model.is_blank(empty(back_color=None))
    assert not model.is_blank(empty(back_color=255)) and not model.is_blank(text("a"))
    with pytest.raises(TypeError):
        model.cell(sheet("S", [None]), 0, 0)
