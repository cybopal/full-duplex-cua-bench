"""Cells and sheets of a spreadsheet snapshot (see ``snapshot_calc`` for the layout)."""
from __future__ import annotations

import copy
import re
from typing import Any, Iterable, Mapping

from .snapshot_documents import without

_ADDRESS = re.compile(r"([A-Z]+)(\d+)")
_LETTERS = 26
_COMPUTED_TYPES = ("VALUE", "FORMULA")
_NUMBER_TYPE = "VALUE"


def column_index(letters: str) -> int:
    """The zero-based index of a column written in letters (``A`` is 0, ``AA`` is 26)."""
    column = 0
    for letter in letters:
        column = column * _LETTERS + ord(letter) - ord("A") + 1
    return column - 1


def position(address: str) -> tuple[int, int]:
    """``(column, row)``, both from zero, of a cell address such as ``B10``."""
    match = _ADDRESS.fullmatch(address)
    return column_index(match[1]), int(match[2]) - 1


def cell_key(address: str) -> str:
    """The key of a cell address in a sheet's ``cells``."""
    column, row = position(address)
    return f"{column},{row}"


def cell(sheet: Mapping[str, Any], address: str) -> Any:
    """The cell at ``address``; None when the sheet has nothing there."""
    return sheet["cells"].get(cell_key(address))


def range_bounds(cells: str) -> list[int]:
    """``[first column, first row, last column, last row]`` of a range such as ``B2:B8``."""
    first, last = cells.split(":")
    return [*position(first), *position(last)]


def range_keys(cells: str) -> list[str]:
    """The keys of the cells of a range, row by row."""
    first_column, first_row, last_column, last_row = range_bounds(cells)
    return [f"{column},{row}" for row in range(first_row, last_row + 1)
            for column in range(first_column, last_column + 1)]


def _content(value: Any) -> Any:
    """A cell without what the application rewrites on saving: the displayed text of numbers and formula
    results, and the formula text of a plain number."""
    if value is None:
        return None
    content = copy.deepcopy(value)
    if content.get("type") in _COMPUTED_TYPES:
        content.pop("text", None)
    if content.get("type") == _NUMBER_TYPE:
        content.pop("formula", None)
    return content


def sheet_equal(sheet: Mapping[str, Any], other: Mapping[str, Any], omit: Iterable[str] = (),
                ignore: Iterable[str] = ()) -> bool:
    """Whether two sheets agree: every property but those in ``ignore``, and the content of every cell whose
    key is not in ``omit``."""
    if without(sheet, "cells", *ignore) != without(other, "cells", *ignore):
        return False
    keys = set(sheet["cells"]) | set(other["cells"])
    return all(_content(sheet["cells"].get(key)) == _content(other["cells"].get(key))
               for key in keys if key not in omit)
