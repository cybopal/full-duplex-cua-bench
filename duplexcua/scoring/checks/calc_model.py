"""The spreadsheet documents of a collected state: how the checks find a workbook, its sheets and cells.

The state lists what the office suite reported under ``uno``: ``{"ok", "error", "documents": [...]}``. A
spreadsheet document has a ``url`` (a ``file://`` URL) and ``sheets``; a sheet has a ``name`` and ``rows``, a
grid of cells ``{"type": "EMPTY" | "VALUE" | "TEXT" | "FORMULA", "value", "string", "formula",
"number_format", "back_color"}``. The state collected before the trial lies under ``initial`` in the same form.

A task names its workbook by ``workbook_path`` (a full path) or, without one, by ``workbook`` (a file name).
Cells and ranges are written the way a spreadsheet shows them (``"D2"``, ``"A2:D101"``) and read as zero-based
``(row, column)`` positions. A sheet is named by ``sheet`` (its exact name) or, for a sheet the trial has to
create, by ``new_sheet`` (the one sheet whose name equals it in the name tier).

A check about a workbook yields nothing when the workbook is not open, and a check about a sheet yields
nothing when the sheet is not there: ``calc.workbook`` and ``calc.sheet_exists`` report that. ``only_with_sheet``
makes a check that reads no sheet of its own depend on a sheet in the same way.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .guest_files import url_file_name, url_is_path

WORKBOOK_PATH, WORKBOOK_NAME = "workbook_path", "workbook"
SHEET, NEW_SHEET, GATE_SHEET = "sheet", "new_sheet", "only_with_sheet"
EMPTY, VALUE, TEXT, FORMULA = "EMPTY", "VALUE", "TEXT", "FORMULA"
NO_COLOR = -1
_CELL_ADDRESS = re.compile(r"([A-Z]+)([1-9][0-9]*)")
Cell = Mapping[str, Any]
Sheet = Mapping[str, Any]


def cell_position(address: str) -> tuple[int, int]:
    """``"D2"`` -> ``(1, 3)``: the zero-based row and column of a cell address."""
    found = _CELL_ADDRESS.fullmatch(address)
    if not found:
        raise ValueError(f"not a cell address: {address!r}")
    column = 0
    for letter in found.group(1):
        column = column * 26 + ord(letter) - ord("A") + 1
    return int(found.group(2)) - 1, column - 1


def range_bounds(cells: str) -> tuple[int, int, int, int]:
    """``"A2:D101"`` -> ``(1, 0, 100, 3)``: first row, first column, last row, last column; a single cell
    address is a range of one cell."""
    first, colon, last = cells.partition(":")
    row, column = cell_position(first)
    last_row, last_column = cell_position(last if colon else first)
    if last_row < row or last_column < column:
        raise ValueError(f"not a range: {cells!r}")
    return row, column, last_row, last_column


def range_positions(ranges: list[str]) -> set[tuple[int, int]]:
    """The positions of every cell of the given cells and ranges."""
    positions = set()
    for cells in ranges:
        row, column, last_row, last_column = range_bounds(cells)
        positions.update((r, c) for r in range(row, last_row + 1) for c in range(column, last_column + 1))
    return positions


def _is_document(url: str, path_or_name: str, by_path: bool) -> bool:
    if by_path:
        return url_is_path(url, path_or_name)
    return url_file_name(url) == path_or_name


def document_at(state: Mapping[str, Any], path_or_name: str) -> Mapping[str, Any] | None:
    """The first open document that is the file ``path_or_name``: compared as a path when it is one (it has
    a ``/`` or starts with ``~``), else by file name."""
    documents = (state.get("uno") or {}).get("documents") or []
    by_path = "/" in path_or_name or path_or_name.startswith("~")
    for document in documents:
        if _is_document(document.get("url", ""), path_or_name, by_path):
            return document
    return None


def find_sheet(document: Mapping[str, Any], name: str) -> Sheet | None:
    """The first sheet of the document with exactly this name."""
    for sheet in document.get("sheets") or []:
        if sheet.get("name") == name:
            return sheet
    return None


def added_sheet(document: Mapping[str, Any], name: str) -> Sheet | None:
    """The sheet whose name equals ``name`` in the name tier, when exactly one does."""
    matches = [sheet for sheet in document.get("sheets") or []
               if name_equal(name, sheet.get("name"), rules=MACOS_RULES)]
    return matches[0] if len(matches) == 1 else None


def sheet_index(document: Mapping[str, Any], sheet: Sheet | None, default: int | None = None) -> int | None:
    """The position of ``sheet`` (the very object) among the document's sheets; ``default`` when it is not
    one of them."""
    for index, candidate in enumerate(document["sheets"]):
        if candidate is sheet:
            return index
    return default


def cell(sheet: Sheet, row: int, column: int) -> Any:
    """The cell at a zero-based position; None outside the collected grid."""
    rows = sheet.get("rows") or []
    if 0 <= row < len(rows) and 0 <= column < len(rows[row]):
        return rows[row][column]
    return None


def is_blank(value: Any) -> bool:
    """Whether a cell holds nothing and has no background colour."""
    if value is None:
        return True
    return value.get("type") == EMPTY and value.get("back_color", NO_COLOR) in (NO_COLOR, None)


@dataclass(frozen=True)
class Workbook:
    """The task's workbook as collected after (``document``) and before (``initial``) the trial; None where
    it was not open."""

    document: Mapping[str, Any] | None
    initial: Mapping[str, Any] | None

    def sheet_pair(self, name: str) -> tuple[Sheet | None, Sheet | None]:
        """The sheet with this name after and before the trial."""
        return find_sheet(self.document, name), find_sheet(self.initial, name) if self.initial else None

    def sheets(self, params: Mapping[str, Any]) -> tuple[Sheet | None, Sheet | None]:
        """The sheet the parameters name, after and before the trial: ``new_sheet`` (which has no
        counterpart before the trial) or ``sheet``."""
        if NEW_SHEET in params:
            return added_sheet(self.document, params[NEW_SHEET]), None
        return self.sheet_pair(params[SHEET])

    def readable(self, params: Mapping[str, Any]) -> bool:
        """Whether the workbook is open and has the sheet ``only_with_sheet`` names, if it names one."""
        if self.document is None:
            return False
        return GATE_SHEET not in params or find_sheet(self.document, params[GATE_SHEET]) is not None


def workbook_name(params: Mapping[str, Any]) -> str:
    """The path or file name the task names its workbook by."""
    return params.get(WORKBOOK_PATH) or params[WORKBOOK_NAME]


def workbook(state: Mapping[str, Any], params: Mapping[str, Any]) -> Workbook:
    """The task's workbook in the final state and in the state collected before the trial."""
    name = workbook_name(params)
    initial = state.get("initial")
    return Workbook(document_at(state, name), document_at(initial, name) if isinstance(initial, dict) else None)
