"""Spreadsheet snapshots: print area, repeated rows, page scaling and the rows a PDF export shows."""
import copy

import pytest

from duplexcua.scoring.checks import snapshot_calc  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner
from duplexcua.scoring.checks.snapshot_calc_print import printed_rows_audit, title_rows_only

RUNNER = RegistryRunner()
PATH = "/w/stock.sheet"
OUTPUT = "/out/stock.pdf"
PARAMS = {"section": "app", "document": PATH, "output": OUTPUT, "print_range": [0, 0, 0, 2, 4], "pages_wide": 1,
          "pages_tall": 0, "scale_check": "fits_width", "key_columns": ["A", "C"], "min_pdf_pages": 2}
SOURCE = "source_preservation:" + PATH
HEADER = "Code Shelf Tag"
ROWS = ["c1 north t1", "c2 north t2", "c3 south t3", "c4 south t4"]


def text(value):
    return {"type": "TEXT", "text": value, "formula": value, "value": 0, "style": "Default", "format": "@"}


def stock():
    cells = {f"{column},{row}": text(word) for row, line in enumerate([HEADER, *ROWS])
             for column, word in enumerate(line.split())}
    first = {"name": "Stock", "cells": cells, "names": {}, "name_ranges": {}, "print_ranges": [], "repeat_rows": False,
             "title_rows": [0, 0, 0, 0, 0], "page": {"ScaleToPagesX": 0, "ScaleToPagesY": 0, "Width": 100}}
    return {"kind": "calc", "sheets": [first], "names": {}, "name_ranges": {}}


def laid_out(original, **settings):
    saved = copy.deepcopy(original)
    first = saved["sheets"][0]
    first.update(print_ranges=[[0, 0, 0, 2, 4]], repeat_rows=True, title_rows=[0, 0, 0, 0, 0])
    first["page"].update(ScaleToPagesX=1, ScaleToPagesY=0)
    first.update({k: v for k, v in settings.items() if k in first})
    first["page"].update({k: v for k, v in settings.items() if k.startswith("Scale")})
    return saved


def pages(*texts):
    return [{"text": t, "width": 10, "height": 10} for t in texts]


def two_pages():
    return pages("\n".join([HEADER, *ROWS[:3]]), "\n".join([HEADER, ROWS[3]]))


def run(saved, original, pdf=None, live=None, **params):
    opened = {"url": "file://" + PATH, "live": saved if live is None else live, "disk": saved, "modified": False}
    before = {"url": "file://" + PATH, "live": original, "disk": original, "modified": False}
    files = {OUTPUT: {"type": "file", "pdf": two_pages() if pdf is None else pdf}}
    state = {"app": {"documents": [opened], "files": files}, "initial": {"app": {"documents": [before], "files": {}}}}
    entry = {"fn": "snapshot_calc.print_layout", "params": {**PARAMS, **params}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state, [entry], "")["checks"]}


def printed(pdf):
    return printed_rows_audit(pdf, stock()["sheets"][0], PARAMS).ok


def test_print_layout():
    original = stock()
    assert run(laid_out(original), original) == {
        "saved_live_matches_disk": True, "sheet_inventory": True, "print_area": True, "repeat_header": True,
        "fits_width": True, "cells_and_formats_preserved": True, "pdf_full_rows_repeated_header": True,
        "other_sheets_preserved": True, "other_names_preserved": True, SOURCE: True}


def test_print_settings():
    original = stock()
    assert run(laid_out(original, print_ranges=[[0, 0, 0, 2, 3]]), original)["print_area"] is False
    assert run(laid_out(original, print_ranges=[[0, 0, 0, 2, 4], [0, 0, 0, 2, 4]]), original)["print_area"] is False
    assert run(laid_out(original, repeat_rows=False), original)["repeat_header"] is False
    assert run(laid_out(original, title_rows=[0, 0, 0, 0, 1]), original)["repeat_header"] is False
    assert run(laid_out(original, title_rows=[0, 0, 0, 2, 0]), original)["repeat_header"] is True
    assert run(laid_out(original, ScaleToPagesX=2), original)["fits_width"] is False
    assert run(laid_out(original, ScaleToPagesY=1), original)["fits_width"] is False
    edited = laid_out(original)
    edited["sheets"][0]["cells"]["1,1"]["text"] = "east"
    edited["sheets"][0]["page"]["Width"] = 90
    checks = run(edited, original)
    assert checks["cells_and_formats_preserved"] is False and checks[SOURCE] is False
    with pytest.raises(KeyError):
        run({"kind": "calc", "sheets": [{"name": "Stock"}], "names": {}}, original)


def test_shown_title_rows_may_span_columns_when_the_flag_says_so():
    original = stock()
    saved = laid_out(original)
    shown = laid_out(original, title_rows=[0, 0, 0, 2, 0])
    assert run(saved, original, live=shown)["saved_live_matches_disk"] is False
    assert run(saved, original, live=shown, title_row_columns_ignored=True)["saved_live_matches_disk"] is True
    other_row = laid_out(original, title_rows=[0, 0, 1, 2, 1])
    assert run(saved, original, live=other_row, title_row_columns_ignored=True)["saved_live_matches_disk"] is False


def test_title_rows_only():
    document = {"kind": "calc", "sheets": [{"title_rows": [0, 1, 2, 5, 3]}, {"title_rows": [0, 5, 2, 1, 3]},
                                           {"title_rows": [0, 1, 2, 5]}, {"title_rows": [0, 1, 2, 5, True]}, {}]}
    assert title_rows_only(document)["sheets"] == [{"title_rows": [0, 0, 2, 0, 3]}, *document["sheets"][1:]]
    assert document["sheets"][0]["title_rows"] == [0, 1, 2, 5, 3]
    other = {"kind": "text", "sheets": [{"title_rows": [0, 1, 2, 5, 3]}]}
    assert title_rows_only(other) == other and title_rows_only(None) is None and title_rows_only("x") == "x"


def test_printed_rows_in_either_reading_order():
    assert printed(two_pages()) is True
    by_column = pages("Code c1 c2 Shelf north north Tag t1 t2", "Code c3 c4 Shelf south south Tag t3 t4")
    assert printed(by_column) is True


def test_printed_rows_failures():
    one_page = pages("\n".join([HEADER, *ROWS]))
    assert printed(one_page) is False                                                  # too few pages
    assert printed(pages("\n".join([HEADER, *ROWS[:3]]), ROWS[3])) is False            # header not repeated
    assert printed(pages("\n".join([HEADER, *ROWS[:2]]), "\n".join([HEADER, ROWS[3]]))) is False     # a row missing
    assert printed(pages("\n".join([HEADER, *ROWS[:3]]), "\n".join([HEADER, ROWS[3], ROWS[3]]))) is False
    assert printed(pages("\n".join([HEADER, ROWS[1], ROWS[0], ROWS[2]]), "\n".join([HEADER, ROWS[3]]))) is False
    swapped = pages("\n".join([HEADER, "c1 north t1", "c2 north t3", "c3 south t2"]), "\n".join([HEADER, ROWS[3]]))
    assert printed(swapped) is False                                                   # a key column out of order
    assert printed(pages(HEADER, "\n".join([HEADER, *ROWS]))) is False                 # a page without rows
    assert printed(pages("\n".join([HEADER, *ROWS[2:]]), "\n".join([HEADER, *ROWS[:2]]))) is False
    assert printed([]) is False
    assert run(laid_out(stock()), stock(), pdf=one_page)["pdf_full_rows_repeated_header"] is False


def test_unreadable_pdf_or_range_is_an_error():
    with pytest.raises(KeyError):
        printed([{"width": 1}])
    with pytest.raises(TypeError):
        printed_rows_audit(two_pages(), {"cells": {}}, PARAMS)
    with pytest.raises(TypeError):
        printed(None)
