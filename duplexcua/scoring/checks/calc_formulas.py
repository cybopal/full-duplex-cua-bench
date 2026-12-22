"""Checks on a column of row formulas: each cell computes its value from cells of its own row."""
from __future__ import annotations

import re
from typing import Any, Iterator, Mapping

from .calc_formats import CURRENCY_FORMATS
from .calc_model import FORMULA, cell, range_bounds, workbook
from .registry import Check, check, register

VALUE_TOLERANCE = 1e-4
_DETAILED_ROWS = 3


def references_own_row(formula: str, row_number: int, columns: list[str]) -> bool:
    """Whether a formula refers to the cell of every one of ``columns`` in row ``row_number`` (absolute or
    relative, in any expression) and to no other row of those columns."""
    text = (formula or "").upper()
    if not text.startswith("="):
        return False
    own = [bool(re.search(rf"(?<![A-Z0-9])\$?{re.escape(column)}\$?{row_number}(?![0-9])", text))
           for column in columns]
    any_column = "|".join(re.escape(column) for column in columns)
    other_rows = [int(found.group(1))
                  for found in re.finditer(rf"(?<![A-Z0-9])\$?(?:{any_column})\$?(\d+)(?![0-9])", text)
                  if int(found.group(1)) != row_number]
    return all(own) and not other_rows


@register("calc.formula_column")
def formula_column(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Three checks on the cells of one column range, named by ``formula_check``, ``value_check`` and
    ``format_check``: every cell is a formula over the cells of ``operand_columns`` in its own row; its value
    is the expected one (``expected_values``, one per cell, within ``1e-4``); its number format shows the
    currency ``number_format.currency`` with ``number_format.decimals`` decimal places.

    Parameters: the workbook, ``sheet``, ``cells`` (a range within one column), the above.
    """
    book = workbook(state, params)
    if book.document is None:
        return
    sheet, _ = book.sheets(params)
    if sheet is None:
        return
    first_row, column, _, _ = range_bounds(params["cells"])
    shows_currency = CURRENCY_FORMATS[params["number_format"]["currency"]]
    decimals = params["number_format"]["decimals"]
    formulas = values = formats = True
    rows: list[dict[str, Any]] = []
    for row, expected in enumerate(params["expected_values"], start=first_row):
        value = cell(sheet, row, column)
        formula = value["formula"] if value else ""
        if not (value and value["type"] == FORMULA
                and references_own_row(formula, row + 1, params["operand_columns"])):
            formulas = False
        if not (value and value["value"] is not None and abs(float(value["value"]) - expected) < VALUE_TOLERANCE):
            values = False
        if not (value and shows_currency(value.get("number_format", ""), decimals)):
            formats = False
        rows.append({"row": row + 1, "formula": formula, "val": value and value.get("value"),
                     "fmt": value and value.get("number_format")})
    yield check(params["formula_check"], formulas, rows[:_DETAILED_ROWS])
    yield check(params["value_check"], values, rows[:_DETAILED_ROWS])
    yield check(params["format_check"], formats, rows[:_DETAILED_ROWS])
