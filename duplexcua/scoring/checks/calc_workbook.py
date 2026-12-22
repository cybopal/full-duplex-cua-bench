"""Checks on a workbook as a whole: is it open, which sheets does it have, how does a sheet present itself."""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .calc_model import NEW_SHEET, added_sheet, cell, workbook, workbook_name
from .registry import Check, check, register

HEADER_CHECK = "header_row_intact"


@register("calc.workbook")
def workbook_open(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``uno_observed``: the office suite answered the collection; ``workbook_open``: the task's workbook is
    open; ``sheets_exact`` (only when it is open): its sheets are exactly ``sheets`` plus, when ``new_sheet``
    is given, one more sheet with that name (name tier).

    Parameters: ``workbook_path`` or ``workbook``; ``sheets`` (sorted names); optionally ``new_sheet``.
    """
    office = state.get("uno") or {}
    yield check("uno_observed", bool(office.get("ok")), office.get("error"))
    document = workbook(state, params).document
    yield check("workbook_open", document is not None, workbook_name(params))
    if document is None:
        return
    names = sorted(sheet["name"] for sheet in document["sheets"])
    if NEW_SHEET in params:
        added = added_sheet(document, params[NEW_SHEET])
        exact = (len(names) == len(params["sheets"]) + 1 and added is not None
                 and sorted(name for name in names if name != added["name"]) == params["sheets"])
    else:
        exact = names == params["sheets"]
    yield check("sheets_exact", exact, names)


@register("calc.sheet_exists")
def sheet_exists(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the workbook has the sheet. Parameters: the workbook, ``sheet`` or
    ``new_sheet``, ``name``."""
    book = workbook(state, params)
    if book.document is None:
        return
    sheet, _ = book.sheets(params)
    yield check(params["name"], sheet is not None)


@register("calc.header_row")
def header_row(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``header_row_intact``: the first cells of the sheet's first row hold the texts ``headers``.
    Parameters: the workbook, ``sheet``, ``headers``."""
    book = workbook(state, params)
    if book.document is None:
        return
    sheet, _ = book.sheets(params)
    if sheet is None:
        return
    found = [cell(sheet, 0, column)["string"] if cell(sheet, 0, column) else ""
             for column in range(len(params["headers"]))]
    yield check(HEADER_CHECK, found == params["headers"], found)


@register("calc.frozen_panes")
def frozen_panes(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the sheet's view is frozen after exactly ``rows`` rows and ``columns``
    columns. The sheet's own view is read; the document's when the sheet reports none.
    Parameters: the workbook, ``sheet``, ``rows``, ``columns``, ``name``."""
    book = workbook(state, params)
    if book.document is None:
        return
    sheet, _ = book.sheets(params)
    if sheet is None:
        return
    view = sheet.get("freeze") or book.document.get("freeze") or {}
    rows = view.get("frozen_rows") if "frozen_rows" in view else view.get("split_row")
    columns = view.get("frozen_columns") if "frozen_columns" in view else view.get("split_column")
    yield check(params["name"],
                view.get("has_frozen_panes") is True and rows == params["rows"] and columns == params["columns"],
                view)
