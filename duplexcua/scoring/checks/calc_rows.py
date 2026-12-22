"""Checks on the records of a table range: all still there, sorted, and filtered by the application.

A table is read from ``rows`` (a range) with ``columns`` saying what each column holds: ``"text"`` or
``"number"`` (compared to six decimals). A row counts as a record when every cell of it is collected and its
number cells are numeric; other rows are left out.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .calc_model import VALUE, Sheet, cell, cell_position, range_bounds, workbook
from .registry import Check, check, register

TEXT_COLUMN, NUMBER_COLUMN = "text", "number"
VALUE_DECIMALS = 6
# How the collection writes the comparison "equals" of a filter condition.
EQUAL_OPERATORS = ("EQUAL", "2", "1")
_SAMPLE = 5


def _number(value: Any) -> float:
    return round(float(value), VALUE_DECIMALS)


def records(sheet: Sheet, params: Mapping[str, Any]) -> list[tuple[int, list]]:
    """``(row position, values)`` for every row of the table that is a record."""
    first_row, first_column, last_row, _ = range_bounds(params["rows"])
    kinds = params["columns"]
    found = []
    for row in range(first_row, last_row + 1):
        cells = [cell(sheet, row, first_column + offset) for offset in range(len(kinds))]
        if not (all(cells) and all(value["type"] == VALUE
                                   for value, kind in zip(cells, kinds) if kind == NUMBER_COLUMN)):
            continue
        found.append((row, [_number(value["value"]) if kind == NUMBER_COLUMN else value["string"]
                            for value, kind in zip(cells, kinds)]))
    return found


def _column_offset(params: Mapping[str, Any], name: str) -> int:
    """The position, within the table, of the column a parameter names by its letter."""
    return cell_position(params[name] + "1")[1] - range_bounds(params["rows"])[1]


def _table(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Sheet, Mapping[str, Any]] | None:
    book = workbook(state, params)
    if book.document is None:
        return None
    sheet, _ = book.sheets(params)
    return None if sheet is None else (sheet, book.document)


@register("calc.rows_kept")
def rows_kept(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the records of the table are exactly ``expected_rows``, in any order.
    Parameters: the workbook, ``sheet``, ``rows``, ``columns``, ``expected_rows``, ``name``."""
    table = _table(state, params)
    if table is None:
        return
    found = records(table[0], params)
    kinds = params["columns"]
    expected = sorted([_number(value) if kind == NUMBER_COLUMN else value for value, kind in zip(row, kinds)]
                      for row in params["expected_rows"])
    actual = sorted(values for _, values in found)
    yield check(params["name"], actual == expected, {"actual_count": len(actual), "expected_count": len(expected)})


@register("calc.rows_sorted")
def rows_sorted(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: every row of the table is a record and the values of ``sort_column``
    never increase from one row to the next.
    Parameters: the workbook, ``sheet``, ``rows``, ``columns``, ``sort_column`` (a column letter), ``name``."""
    table = _table(state, params)
    if table is None:
        return
    first_row, _, last_row, _ = range_bounds(params["rows"])
    offset = _column_offset(params, "sort_column")
    values = [row_values[offset] for _, row_values in records(table[0], params)]
    descending = (len(values) == last_row - first_row + 1
                  and all(values[i] >= values[i + 1] for i in range(len(values) - 1)))
    yield check(params["name"], descending, {"first": values[:_SAMPLE], "last": values[-_SAMPLE:]})


@register("calc.rows_filtered")
def rows_filtered(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: of the table's records, exactly those whose ``filter_column`` holds
    ``filter_value`` are visible, and there is at least one visible and one hidden record.
    Parameters: the workbook, ``sheet``, ``rows``, ``columns``, ``filter_column`` (a column letter),
    ``filter_value``, ``name``."""
    table = _table(state, params)
    if table is None:
        return
    sheet = table[0]
    offset = _column_offset(params, "filter_column")
    hidden_rows = sheet.get("row_hidden") or []
    exact, visible_matches, hidden_others = True, 0, 0
    for row, values in records(sheet, params):
        hidden = bool(hidden_rows[row]) if row < len(hidden_rows) else False
        if values[offset] == params["filter_value"]:
            if hidden:
                exact = False
            else:
                visible_matches += 1
        elif not hidden:
            exact = False
        else:
            hidden_others += 1
    yield check(params["name"], exact and visible_matches > 0 and hidden_others > 0,
                {"visible_matches": visible_matches, "hidden_others": hidden_others})


def filter_conditions(document: Mapping[str, Any], sheet_name: str) -> list[dict[str, Any]]:
    """Every condition of a filter the application holds for the sheet: those of the database ranges on it
    and those of the sheet's own filter, each with ``start_col``, the first column of the filtered area."""
    index = None
    for position, sheet in enumerate(document.get("sheets") or []):
        if sheet.get("name") == sheet_name:
            index = sheet.get("index", position)
            break
    conditions = []
    for name, details in (document.get("database_range_details") or {}).items():
        area = details.get("area") or []
        if len(area) >= 5 and index is not None and int(area[0]) != int(index):
            continue
        start_column = int(area[1]) if len(area) >= 2 else 0
        for condition in details.get("filter_fields") or []:
            conditions.append({"source": f"db:{name}", "start_col": start_column, "area": area, **condition})
    for condition in (document.get("sheet_filters") or {}).get(sheet_name) or []:
        area = condition.get("area") or []
        start_column = int(area[1]) if len(area) >= 2 else 0
        conditions.append({"source": f"sheet:{sheet_name}", "start_col": start_column, **condition})
    return conditions


@register("calc.filter_condition")
def filter_condition(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the application holds a filter on the sheet with the condition
    "``filter_column`` equals ``filter_value``" (hiding rows by hand is not a filter).
    Parameters: the workbook, ``sheet``, ``filter_column`` (a column letter), ``filter_value``, ``name``."""
    table = _table(state, params)
    if table is None:
        return
    column = cell_position(params["filter_column"] + "1")[1]
    conditions = filter_conditions(table[1], params["sheet"])
    matched = any(int(condition.get("start_col", 0)) + int(condition.get("field", -1)) == column
                  and str(condition.get("string_value", "")).strip() == params["filter_value"]
                  and str(condition.get("operator", "")).upper() in EQUAL_OPERATORS
                  for condition in conditions)
    yield check(params["name"], matched, conditions)
