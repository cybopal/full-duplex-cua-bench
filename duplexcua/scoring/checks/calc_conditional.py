"""Conditional formatting that highlights the cells of a column range above a threshold.

A sheet lists its conditional formats as ``{"range_addrs": [[sheet, column, row, last column, last row]],
"entries": [{"operator", "formula1", "style_name"}]}``; the document maps a style name to its properties under
``cell_styles``. A condition is accepted when it can be proved to mean "this cell is greater than the
threshold": either the comparison "cell value greater than" an expression equal to the threshold, or a formula
that compares the cell itself, by a relative reference or by an absolute one that happens to be right, with
a linear expression. Formulas are parsed, never evaluated; anything else is not accepted.
"""
from __future__ import annotations

import ast
import colorsys
import re
from fractions import Fraction
from typing import Any, Iterator, Mapping

from .calc_model import range_bounds, sheet_index, workbook
from .registry import Check, check, register

# How the collection writes the two kinds of condition.
OPERATOR_GREATER, OPERATOR_FORMULA = 2, 9
_MAX_COLOR = 0xFFFFFF
_RED_HUE_DEGREES, _MIN_SATURATION, _MIN_LIGHTNESS = 15, 0.40, 0.60
# An optional sheet name, a column, an optional ``$`` before the row, a row.
_REFERENCE = re.compile(r"(?:(\$?(?:'[^']+'|[A-Za-z_][\w ]*))\.)?(\$?[A-Za-z]+)(\$?)([0-9]+)")
_VARIABLE = "X"
_UNPROVABLE = (ValueError, SyntaxError, ZeroDivisionError, TypeError, RecursionError)


def is_light_red(color: Any) -> bool:
    """Whether an RGB colour number is a light red: hue within 15 degrees of red, saturation at least 40 %,
    lightness from 60 % to below 100 %."""
    if not isinstance(color, int) or isinstance(color, bool) or not 0 <= color <= _MAX_COLOR:
        return False
    red, green, blue = (color >> 16) & 255, (color >> 8) & 255, color & 255
    hue, lightness, saturation = colorsys.rgb_to_hls(red / 255, green / 255, blue / 255)
    return ((hue * 360 <= _RED_HUE_DEGREES or hue * 360 >= 360 - _RED_HUE_DEGREES)
            and saturation >= _MIN_SATURATION and _MIN_LIGHTNESS <= lightness < 1)


FILLS = {"light_red": is_light_red}


def _linear(node: ast.expr) -> tuple[Fraction, Fraction]:
    """``(a, b)`` with the expression equal to ``a * cell + b``; raises for anything not linear."""
    if isinstance(node, ast.Name) and node.id == _VARIABLE:
        return Fraction(1), Fraction(0)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return Fraction(0), Fraction(str(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        a, b = _linear(node.operand)
        return (a, b) if isinstance(node.op, ast.UAdd) else (-a, -b)
    if not isinstance(node, ast.BinOp):
        raise ValueError("unsupported expression")
    a, b = _linear(node.left)
    c, d = _linear(node.right)
    if isinstance(node.op, ast.Add):
        return a + c, b + d
    if isinstance(node.op, ast.Sub):
        return a - c, b - d
    if isinstance(node.op, ast.Mult):
        if a and c:
            raise ValueError("not linear")
        return a * d + b * c, b * d
    if isinstance(node.op, ast.Div) and c == 0 and d:
        return a / d, b / d
    raise ValueError("unsupported arithmetic")


def compared_cell(formula: Any, sheet_name: str, column: str, threshold: float) -> tuple[int, bool] | None:
    """``(row number, row is absolute)`` of the one cell of ``column`` that the formula proves to be greater
    than ``threshold``; None when the formula is anything else."""
    text = str(formula).strip().lstrip("=").strip()
    references: list[tuple[int, bool]] = []

    def replace(found: re.Match) -> str:
        sheet = (found[1] or "").lstrip("$").strip("'")
        if sheet and sheet != sheet_name:
            raise ValueError("another sheet")
        if found[2].lstrip("$").upper() != column:
            raise ValueError("another column")
        references.append((int(found[4]), bool(found[3])))
        return _VARIABLE
    try:
        tree = ast.parse(_REFERENCE.sub(replace, text), mode="eval").body
        if (not isinstance(tree, ast.Compare) or len(tree.ops) != 1 or not isinstance(tree.ops[0], (ast.Gt, ast.Lt))
                or not references or len(set(references)) != 1):
            return None
        a, b = _linear(tree.left)
        c, d = _linear(tree.comparators[0])
        a, b = a - c, b - d
        if isinstance(tree.ops[0], ast.Lt):
            a, b = -a, -b
        return references[0] if a > 0 and -b / a == threshold else None
    except _UNPROVABLE:
        return None


def highlights_above(formats: Any, styles: Mapping[str, Any], sheet_position: int, params: Mapping[str, Any]) -> bool:
    """Whether the conditional formats cover exactly the cells of ``cells``, each once, every one with a
    single condition "greater than ``threshold``" about the cell itself and a style filled as ``fill``."""
    first_row, column, last_row, _ = range_bounds(params["cells"])
    column_letter = re.sub(r"\d", "", params["cells"].partition(":")[0])
    first_cell = f"{column_letter}{first_row + 1}"
    filled = FILLS[params["fill"]]
    covered: set[int] = set()
    for entry_format in formats:
        areas = entry_format.get("range_addrs") or []
        entries = entry_format.get("entries") or []
        if not areas or len(entries) != 1:
            return False
        entry = entries[0]
        if not filled((styles.get(entry.get("style_name")) or {}).get("back_color")):
            return False
        operator = entry.get("operator")
        formula = str(entry.get("formula1", "")).strip().lstrip("=")
        reference = None
        if operator == OPERATOR_GREATER:
            proved = compared_cell(f"{first_cell} > ({formula})", params["sheet"], column_letter, params["threshold"])
            if proved != (first_row + 1, False):
                return False
        elif operator == OPERATOR_FORMULA:
            reference = compared_cell(formula, params["sheet"], column_letter, params["threshold"])
            if reference is None:
                return False
        else:
            return False
        # A relative reference is written for the first cell of the format's first area.
        origin_row = areas[0][2]
        for area in areas:
            if len(area) != 5:
                return False
            area_sheet, area_column, area_row, area_last_column, area_last_row = area
            if (area_sheet != sheet_position or area_column != column or area_last_column != column
                    or not first_row <= area_row <= area_last_row <= last_row):
                return False
            for row in range(area_row, area_last_row + 1):
                if row in covered:
                    return False
                if reference:
                    referenced = reference[0] - 1 + (0 if reference[1] else row - origin_row)
                    if referenced != row:
                        return False
                covered.add(row)
    return covered == set(range(first_row, last_row + 1))


@register("calc.conditional_format")
def conditional_format(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: conditional formatting gives exactly the cells ``cells`` (a range
    within one column) the fill ``fill`` when their value is greater than ``threshold``.
    Parameters: the workbook, ``sheet``, ``cells``, ``threshold``, ``fill`` (``"light_red"``), ``name``."""
    book = workbook(state, params)
    if book.document is None:
        return
    sheet, _ = book.sheets(params)
    if sheet is None:
        return
    formats = sheet.get("conditional_formats") or []
    styles = book.document.get("cell_styles") or {}
    ok = highlights_above(formats, styles, sheet_index(book.document, sheet), params)
    yield check(params["name"], ok, {"cfs": formats})
