"""Checks on spreadsheets collected as snapshots.

A spreadsheet snapshot is ``{"kind", "sheets", "names", "name_ranges"}``; a sheet is ``{"name", "cells",
"names", "name_ranges", "print_ranges", "repeat_rows", "title_rows", "page", ...}``:

``cells``          ``{"<column>,<row>": {"type", "text", "formula", "value", "style", "format",
                   "validation"?}}``, both indices from zero
``names``          named ranges as written (``{name: reference}``), of the sheet or of the document;
                   ``name_ranges`` gives, where collected, the cells each resolves to as
                   ``[sheet, first column, first row, last column, last row]``
``print_ranges``   the print areas, each in the same five-number form
``title_rows``     the rows repeated on every printed page, in that form; ``repeat_rows`` says whether
                   they are
``page``           the page style, with ``ScaleToPagesX`` / ``ScaleToPagesY``

Cell addresses in parameters are written as in the application (``B10``, ``B2:B8``). Every function looks at
the first sheet, audits the saved documents as ``snapshot_documents`` describes, adds ``sheet_inventory``
before and ``other_sheets_preserved``, ``other_names_preserved`` after its own findings, and then the
``source_preservation:<path>`` checks.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal
from .registry import Check, register
from .snapshot_calc_print import printed_rows_audit, title_rows_only
from .snapshot_documents import Finding, document_checks, finding, preserved, without
from .snapshot_sheets import cell, cell_key, range_bounds, range_keys, sheet_equal

CELLS_PRESERVED = "cells_and_formats_preserved"
_FIRST_SHEET = 0
_QUOTED = re.compile(r'"([^"]*)"')
_LIST_VALIDATION = "LIST"
_LIST_SHOWN = (1, 2)
_STOP_ALERT = "STOP"
_ENTERED_FIELDS = ("text", "formula", "type", "value")
_FORMULA_TYPE = "FORMULA"
# How a formula that sums one named range may be stored, upper-cased and without spaces.
_SUM_SPELLINGS = ("=SUM({})", "=SUM(({}))", "=SUM(+{})")
_SUM_TOLERANCE = 1e-7
_NAME_PARTS = ("names", "name_ranges")


def _inventory(sheets: Any, before: Any) -> Finding:
    return finding("sheet_inventory", len(sheets) == len(before))


def _others(saved: Any, original: Any, new_names: tuple[str, ...] = ()) -> Iterator[Finding]:
    yield preserved("other_sheets_preserved", saved["sheets"][1:] == original["sheets"][1:])
    yield preserved("other_names_preserved", without(saved["names"], *new_names) == original["names"])


def _is_choice_list(validation: Mapping[str, Any], choices: list[str]) -> bool:
    values = _QUOTED.findall(validation.get("formula1", ""))
    if not values:
        values = validation.get("formula1", "").split("\n")
    return (validation.get("type") == _LIST_VALIDATION and len(values) == len(choices)
            and all(sum(text_equal(want, got, rules=MACOS_RULES) for got in values) == 1 for want in choices)
            and all(sum(text_equal(want, got, rules=MACOS_RULES) for want in choices) == 1 for got in values)
            and validation.get("show_list") in _LIST_SHOWN and validation.get("show_error") is True
            and validation.get("alert") == _STOP_ALERT)


def _validation_audit(saved: Any, original: Any, data: Mapping[str, Any],
                      params: Mapping[str, Any]) -> Iterator[Finding]:
    sheets, before = saved["sheets"], original["sheets"]
    sheet, sheet_before = sheets[_FIRST_SHEET], before[_FIRST_SHEET]
    yield _inventory(sheets, before)
    keys = range_keys(params["validation_range"])
    valid = True
    for key in keys:
        valid &= _is_choice_list(sheet["cells"].get(key, {}).get("validation", {}), params["validation_values"])
    yield finding(params["validation_check"], valid)
    entry = cell_key(params["entry_cell"])
    yield finding(params["entry_check"],
                  text_equal(params["entry_text"], cell(sheet, params["entry_cell"])["text"], rules=MACOS_RULES))
    expected = copy.deepcopy(sheet_before)
    for key in keys:
        expected["cells"][key]["validation"] = sheet["cells"][key]["validation"]
    for field in _ENTERED_FIELDS:
        expected["cells"][entry][field] = sheet["cells"][entry][field]
    yield preserved(CELLS_PRESERVED, sheet_equal(sheet, expected))
    yield from _others(saved, original)


@register("snapshot_calc.list_validation")
def list_validation(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A range of cells accepts only a list of values, and one of them was entered in a cell.

    ``<validation_check>``            every cell of ``validation_range`` has a list validation with exactly
                                      ``validation_values`` (equal as text, any order), shows the list and
                                      stops other input with an error
    ``<entry_check>``                 ``entry_cell`` shows ``entry_text`` (equal as text)
    ``cells_and_formats_preserved``   apart from those validations and the content of ``entry_cell``, the
                                      sheet is as before

    Parameters: ``section``, ``document``, ``validation_range``, ``validation_values``, ``validation_check``,
    ``entry_cell``, ``entry_text``, ``entry_check``.
    """
    yield from document_checks(state, params, _validation_audit)


def _named_sum_audit(saved: Any, original: Any, data: Mapping[str, Any],
                     params: Mapping[str, Any]) -> Iterator[Finding]:
    name, cells, target = params["range_name"], params["range_cells"], params["formula_cell"]
    sheets, before = saved["sheets"], original["sheets"]
    sheet, sheet_before = sheets[_FIRST_SHEET], before[_FIRST_SHEET]
    yield _inventory(sheets, before)
    local = name in sheet.get("names", {})
    names = sheet.get("names", {}) if local else saved["names"]
    ranges = sheet.get("name_ranges", {}) if local else saved.get("name_ranges", {})
    written = names.get(name, "").replace("$", "").replace("'", "")
    resolved = ranges.get(name)
    if "name_ranges" in sheet if local else "name_ranges" in saved:
        defined = resolved == [_FIRST_SHEET, *range_bounds(cells)]
    else:
        defined = sheet["name"] == params["range_sheet"] and written in (f"{params['range_sheet']}.{cells}", cells)
    yield finding("named_range", defined)
    yield preserved("other_sheet_names_preserved",
                    without(sheet.get("names", {}), name) == sheet_before.get("names", {})
                    and without(sheet.get("name_ranges", {}), name) == sheet_before.get("name_ranges", {}))
    result = cell(sheet, target)
    formula = result["formula"].upper().replace(" ", "")
    spellings = tuple(spelling.format(name.upper()) for spelling in _SUM_SPELLINGS)
    yield finding("named_sum_formula_value",
                  formula in spellings and result["type"] == _FORMULA_TYPE
                  and abs(result["value"] - sum(sheet_before["cells"].get(key)["value"] for key in range_keys(cells)))
                  < _SUM_TOLERANCE)
    yield preserved(CELLS_PRESERVED,
                    sheet_equal(sheet, sheet_before, omit=[cell_key(target)], ignore=_NAME_PARTS)
                    and result["style"] == cell(sheet_before, target)["style"]
                    and result["format"] == cell(sheet_before, target)["format"])
    yield from _others(saved, original, (name,))


@register("snapshot_calc.named_range_sum")
def named_range_sum(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A range of cells was given a name and a cell sums it by that name.

    ``named_range``                   the name ``range_name`` (of the sheet, else of the document) resolves to
                                      ``range_cells`` on the first sheet; when the snapshot has no resolved
                                      ranges: the sheet is ``range_sheet`` and the name is written as those
                                      cells
    ``other_sheet_names_preserved``   the sheet's other names are as before
    ``named_sum_formula_value``       ``formula_cell`` holds a formula summing the name, and its value is the
                                      sum of the initial values of ``range_cells``
    ``cells_and_formats_preserved``   apart from the content of ``formula_cell`` and the names, the sheet is
                                      as before; the cell kept its style and number format

    The document's names besides ``range_name`` must be as before. Parameters: ``section``, ``document``,
    ``range_name``, ``range_sheet``, ``range_cells``, ``formula_cell``.
    """
    yield from document_checks(state, params, _named_sum_audit)


def _print_audit(saved: Any, original: Any, data: Mapping[str, Any],
                 params: Mapping[str, Any]) -> Iterator[Finding]:
    area = params["print_range"]
    sheets, before = saved["sheets"], original["sheets"]
    sheet, sheet_before = sheets[_FIRST_SHEET], before[_FIRST_SHEET]
    first_row = area[2]
    yield _inventory(sheets, before)
    yield finding("print_area", sheet["print_ranges"] == [area])
    yield finding("repeat_header", sheet["repeat_rows"] is True and sheet["title_rows"][2] == first_row
                  and sheet["title_rows"][4] == first_row)
    yield finding(params["scale_check"], sheet["page"]["ScaleToPagesX"] == params["pages_wide"]
                  and sheet["page"]["ScaleToPagesY"] == params["pages_tall"])
    expected = copy.deepcopy(sheet_before)
    for key in ("print_ranges", "repeat_rows", "title_rows"):
        expected[key] = sheet[key]
    for key in ("ScaleToPagesX", "ScaleToPagesY"):
        expected["page"][key] = sheet["page"][key]
    yield preserved(CELLS_PRESERVED, sheet_equal(sheet, expected))
    pages = data["files"].get(params["output"], {}).get("pdf", [])
    yield printed_rows_audit(pages, sheet_before, params)
    yield from _others(saved, original)


def _saved_projection(params: Mapping[str, Any]):
    return title_rows_only if params.get("title_row_columns_ignored") else None


@register("snapshot_calc.print_layout")
def print_layout(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A print area with a repeated header row was set, scaled to the page width, and exported as PDF.

    ``print_area``                      the only print area is ``print_range``
    ``repeat_header``                   the first row of that area, alone, repeats on every page
    ``<scale_check>``                   the page style scales to ``pages_wide`` by ``pages_tall`` pages
    ``cells_and_formats_preserved``     apart from those settings the sheet is as before
    ``pdf_full_rows_repeated_header``   the PDF ``output`` holds the rows of the area in order, the header
                                        on each of its at least ``min_pdf_pages`` pages (see
                                        ``snapshot_calc_print``)

    With ``title_row_columns_ignored`` the column span of the repeated rows does not count when the shown
    document is compared with the saved one (the file format does not keep it). Parameters: ``section``,
    ``document``, ``output``, ``print_range``, ``pages_wide``, ``pages_tall``, ``scale_check``,
    ``key_columns``, ``min_pdf_pages``, ``title_row_columns_ignored``.
    """
    yield from document_checks(state, params, _print_audit, projection=_saved_projection(params))
