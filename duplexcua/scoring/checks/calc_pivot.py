"""Checks on the pivot table of a sheet: where it reads from, how it is laid out, and what it shows.

A sheet lists its pivot tables as ``{"source_range": [sheet, column, row, last column, last row],
"output_range": the same form, "fields": [{"name", "orientation", "function"}]}``.

Expected sums are given per label (``expected_region_sums``); the label ``total_key`` stands for the grand
total, which the table may show under any of ``total_labels``.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .calc_model import VALUE, Sheet, cell, find_sheet, is_blank, range_bounds, sheet_index, workbook
from .registry import Check, check, register

ROW_FIELD, DATA_FIELD = "ROW", "DATA"
SUM_TOLERANCE = 1e-2
SUM_DECIMALS = 2
COUNT_CHECK = "native_pivot_table_exists"
NO_PIVOT = "no pivot"
_SAMPLE = 5


def _added_sheet(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Sheet, Mapping[str, Any]] | None:
    book = workbook(state, params)
    if book.document is None:
        return None
    sheet, _ = book.sheets(params)
    return None if sheet is None else (sheet, book.document)


@register("calc.pivot_table")
def pivot_table(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``native_pivot_table_exists``: the sheet has exactly one pivot table; then, about its first one (both
    failed when there is none):

    ``source_check``  it reads ``source_range`` of the sheet ``source_sheet``
    ``fields_check``  ``row_field`` is a row field, ``data_field`` is the only data field and is summarised by
                      one of ``functions``

    Parameters: the workbook, ``sheet`` or ``new_sheet``, the above.
    """
    found = _added_sheet(state, params)
    if found is None:
        return
    sheet, document = found
    pivots = sheet.get("pivots") or []
    yield check(COUNT_CHECK, len(pivots) == 1, len(pivots))
    if not pivots:
        yield check(params["source_check"], False, NO_PIVOT)
        yield check(params["fields_check"], False, NO_PIVOT)
        return
    pivot = pivots[0]
    source = pivot.get("source_range")
    row, column, last_row, last_column = range_bounds(params["source_range"])
    source_sheet = find_sheet(document, params["source_sheet"])
    yield check(params["source_check"],
                source == [sheet_index(document, source_sheet, -1), column, row, last_column, last_row], source)
    fields = {field["name"]: field for field in (pivot.get("fields") or [])}
    in_rows = (fields.get(params["row_field"]) or {}).get("orientation") == ROW_FIELD
    data = fields.get(params["data_field"]) or {}
    summed = data.get("orientation") == DATA_FIELD and data.get("function") in params["functions"]
    yield check(params["fields_check"],
                in_rows and summed and [field.get("name") for field in pivot.get("fields", [])
                                        if field.get("orientation") == DATA_FIELD] == [params["data_field"]],
                {"row": fields.get(params["row_field"]), "data": data})


def shown_sums(sheet: Sheet, document: Mapping[str, Any]) -> tuple[dict[str, float], list] | None:
    """``({label: value}, cells outside the table)`` read from the output range of the sheet's first pivot
    table: a label is a text in the range's first column, its value the number next to it; the cells outside
    are the sheet's non-blank ones. None when the table has no output range on this sheet."""
    pivots = sheet.get("pivots") or []
    output = pivots[0].get("output_range") if pivots else None
    if not (output and len(output) == 5 and output[0] == sheet_index(document, sheet)):
        return None
    _, column, row, last_column, last_row = output
    sums: dict[str, float] = {}
    for position in range(row, last_row + 1):
        label = cell(sheet, position, column)
        value = cell(sheet, position, column + 1) if column + 1 <= last_column else None
        if label and label.get("string") and value and value.get("type") == VALUE:
            sums[label["string"].strip()] = round(float(value["value"]), SUM_DECIMALS)
    outside = []
    for row_position, cells in enumerate(sheet.get("rows") or []):
        for column_position, value in enumerate(cells):
            if row <= row_position <= last_row and column <= column_position <= last_column:
                continue
            if not is_blank(value):
                outside.append((row_position + 1, column_position + 1, value.get("string")))
    return sums, outside


@register("calc.pivot_sums")
def pivot_sums(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the pivot table shows every expected sum next to a label containing
    its label (the grand total next to one of ``total_labels``), and the sheet holds nothing outside the table.
    Parameters: the workbook, ``sheet`` or ``new_sheet``, ``expected_region_sums``, ``total_key``,
    ``total_labels``, ``name``."""
    found = _added_sheet(state, params)
    if found is None:
        return
    sheet, document = found
    expected = params["expected_region_sums"]
    sums, outside = shown_sums(sheet, document) or ({}, [])
    groups_shown = all(
        any(label in shown and abs(value - expected[label]) < SUM_TOLERANCE for shown, value in sums.items())
        for label in expected if label != params["total_key"])
    total_shown = any(any(label in shown for label in params["total_labels"])
                      and abs(value - expected[params["total_key"]]) < SUM_TOLERANCE
                      for shown, value in sums.items())
    yield check(params["name"], groups_shown and total_shown and not outside,
                {"found": sums, "expected": expected, "extra_cells": outside[:_SAMPLE]})
