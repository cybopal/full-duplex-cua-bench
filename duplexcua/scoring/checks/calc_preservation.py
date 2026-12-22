"""Checks that a trial left a sheet, or the workbook's directory, as it was apart from what its task changes.

Two cells are the same when their type, value (to six decimals), text, formula, number format and background
colour agree; an empty cell is compared by its background colour only. A sheet is compared cell by cell over
the larger of the two collected grids.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .calc_model import (EMPTY, NO_COLOR, VALUE, Sheet, cell, cell_position, range_bounds, range_positions,
                         workbook)
from .registry import Check, check, register

VALUE_DECIMALS = 6
# A comparison stops after this many differing cells.
REPORTED_DIFFERENCES = 5
_NUMBER_FORMAT_FIELD = 4
_FILLED_FIELDS = 6
SHEET_MISSING = "sheet missing"
PRESERVED = "sheet_preserved"
EXTRA_FILES_CHECK = "no_extra_workspace_files"


def cell_signature(value: Any) -> tuple:
    """What two cells are compared by."""
    if value is None or value.get("type") == EMPTY:
        return (EMPTY, None, "", "", value.get("back_color", NO_COLOR) if isinstance(value, dict) else NO_COLOR)
    number = round(float(value["value"]), VALUE_DECIMALS) if value.get("value") is not None else None
    return (value.get("type"), number, value.get("string", ""), value.get("formula", ""),
            value.get("number_format", ""), value.get("back_color", NO_COLOR))


def _without_number_format(signature: tuple) -> tuple:
    return signature[:_NUMBER_FORMAT_FIELD] + ("",) + signature[_NUMBER_FORMAT_FIELD + 1:]


def sheet_differences(before: Sheet | None, after: Sheet, changeable: set[tuple[int, int]],
                      any_number_format: set[tuple[int, int]]) -> list[dict[str, Any]]:
    """The first cells (at most ``REPORTED_DIFFERENCES``) that differ between two collections of a sheet.

    Positions in ``changeable`` are not compared; at positions in ``any_number_format`` two non-empty cells
    may differ in their number format. Without a sheet to compare with nothing differs.
    """
    if before is None:
        return []
    rows_before, rows_after = before.get("rows") or [], after.get("rows") or []
    n_rows = max(len(rows_before), len(rows_after))
    n_columns = max(max((len(row) for row in rows_before), default=0),
                    max((len(row) for row in rows_after), default=0))
    differences: list[dict[str, Any]] = []
    for row in range(n_rows):
        for column in range(n_columns):
            if (row, column) in changeable:
                continue
            was, now = cell_signature(cell(before, row, column)), cell_signature(cell(after, row, column))
            if (row, column) in any_number_format and len(was) == len(now) == _FILLED_FIELDS:
                was, now = _without_number_format(was), _without_number_format(now)
            if was != now:
                differences.append({"row": row + 1, "col": column + 1, "init": was, "final": now})
                if len(differences) >= REPORTED_DIFFERENCES:
                    return differences
    return differences


def _appearance(sheet: Sheet, row: int, column: int) -> tuple:
    value = cell(sheet, row, column) or {}
    return value.get("back_color", NO_COLOR), value.get("number_format", "")


def appearance_differences(before: Sheet, after: Sheet, cells: str) -> list[dict[str, Any]]:
    """The columns of a range whose cells do not show the same background colours and number formats as
    before, each as many times: rows may have been reordered, nothing may have been repainted."""
    first_row, first_column, last_row, last_column = range_bounds(cells)
    rows = range(first_row, last_row + 1)
    differences = []
    for column in range(first_column, last_column + 1):
        was = sorted(_appearance(before, row, column) for row in rows)
        now = sorted(_appearance(after, row, column) for row in rows)
        if was != now:
            differences.append({"col": column + 1, "init_sample": was[:2], "final_sample": now[:2]})
    return differences


def _holds(value: Any, expected: Mapping[str, Any]) -> Any:
    if "string" in expected:
        return value and value["string"] == expected["string"]
    return value and value["type"] == VALUE and value["value"] == expected["value"]


def cells_hold(sheet: Sheet, expected_cells: list[Mapping[str, Any]]) -> bool:
    """Whether every listed cell holds what is expected of it: ``{"cell", "string"}`` its text,
    ``{"cell", "value"}`` that number as a numeric cell."""
    found = [cell(sheet, *cell_position(expected["cell"])) for expected in expected_cells]
    return all(_holds(value, expected) for value, expected in zip(found, expected_cells))


@register("calc.sheet_preserved")
def sheet_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the sheet ``sheet`` is cell by cell what it was before the trial.

    Parameters: the workbook, ``sheet``, ``name``; optionally ``changeable`` (cells and ranges the task may
    change), ``any_number_format`` (cells whose number format may change), ``same_appearance`` (a range,
    usually the changeable one, in which every column must keep its background colours and number formats
    as a whole), ``expected_cells`` (cells that must hold a given text or number whatever the state before
    the trial), ``fails_when_missing`` (true: a missing sheet is a failed check instead of no check),
    ``only_with_sheet``.
    """
    book = workbook(state, params)
    if not book.readable(params):
        return
    sheet, before = book.sheet_pair(params["sheet"])
    if sheet is None:
        if params.get("fails_when_missing"):
            yield check(params["name"], False, SHEET_MISSING)
        return
    content = cells_hold(sheet, params["expected_cells"]) if "expected_cells" in params else True
    differences = sheet_differences(before, sheet, range_positions(params.get("changeable", [])),
                                    range_positions(params.get("any_number_format", [])))
    repainted = (appearance_differences(before, sheet, params["same_appearance"])
                 if "same_appearance" in params and before is not None else [])
    ok = bool(content and not differences and not repainted)
    yield check(params["name"], ok, PRESERVED if ok else {"cells": differences, "appearance": repainted})


@register("calc.workspace_preserved")
def workspace_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the file ``guard_file`` of the workbook's directory still has the digest ``guard_sha256``;
    ``no_extra_workspace_files`` (only when the directory was collected before the trial): no file was added.

    Parameters: the workbook, ``guard_file``, ``guard_sha256``, ``name``; optionally ``only_with_sheet``.
    """
    if not workbook(state, params).readable(params):
        return
    files = state.get("workspace_files") or {}
    entry = files.get(params["guard_file"])
    yield check(params["name"], isinstance(entry, dict) and entry.get("sha256") == params["guard_sha256"], entry)
    initial = state.get("initial")
    before = initial.get("workspace_files") if isinstance(initial, dict) else None
    if isinstance(before, dict):
        extra = sorted(name for name in files.keys() if name not in before)
        yield check(EXTRA_FILES_CHECK, not extra, {"extra": extra})
