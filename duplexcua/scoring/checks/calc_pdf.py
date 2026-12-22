"""Checks on the PDF a spreadsheet task exports.

The state lists the collected PDF files under ``pdfs``: ``{path: {"is_pdf_header", "page_count", "size",
"pages": [{"text"}], "has_vector_or_image_graphics"}}``. The task's export is the one file in the directory
of ``pdf_path`` whose name equals its file name in the name tier; with none or several there is no export.

Expected sums are given per label (``expected_region_sums``); the label ``total_key`` stands for the grand
total, which the export may print under any of ``total_labels``.
"""
from __future__ import annotations

import os
import re
from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .calc_model import workbook
from .registry import Check, check, register

EXPORTED_CHECK = "pdf_exported"
NO_PAGES = "no pdf pages"
SUM_TOLERANCE = 1e-2
WHOLE_TOLERANCE = 1e-4
_NUMBER = re.compile(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?(?![A-Za-z0-9.])")
_SNIPPET = 300


def exported_pdf(state: Mapping[str, Any], path: str) -> Any:
    """The record of the task's exported PDF; None when no file, or more than one, has its name."""
    directory, name = os.path.split(path)
    matches = [record for found, record in (state.get("pdfs") or {}).items()
               if os.path.dirname(found) == directory
               and name_equal(name, os.path.basename(found), rules=MACOS_RULES)]
    return matches[0] if len(matches) == 1 else None


def page_text(pdf: Any) -> str | None:
    """The text of all pages joined by line breaks; None when the record has no pages."""
    if isinstance(pdf, dict) and pdf.get("pages"):
        return "\n".join(page.get("text", "") for page in pdf["pages"])
    return None


@register("calc.pdf_exported")
def pdf_exported(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``pdf_exported``: the export exists, is a PDF and has at least one page.
    Parameters: the workbook, ``pdf_path``; optionally ``only_with_sheet``."""
    if not workbook(state, params).readable(params):
        return
    pdf = exported_pdf(state, params["pdf_path"])
    yield check(EXPORTED_CHECK,
                isinstance(pdf, dict) and pdf.get("is_pdf_header") is True and (pdf.get("page_count") or 0) >= 1,
                pdf and {"page_count": pdf.get("page_count"), "size": pdf.get("size")})


@register("calc.pdf_text")
def pdf_text(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the export's text contains every string of ``required_text`` and none
    of ``forbidden_text``, and its pages hold graphics.
    Parameters: the workbook, ``pdf_path``, ``required_text``, ``forbidden_text``, ``name``; optionally
    ``only_with_sheet``."""
    if not workbook(state, params).readable(params):
        return
    pdf = exported_pdf(state, params["pdf_path"])
    text = page_text(pdf)
    if text is None:
        yield check(params["name"], False, NO_PAGES)
        return
    has_data = all(token in text for token in params["required_text"])
    nothing_forbidden = all(token not in text for token in params["forbidden_text"])
    has_graphics = bool(pdf.get("has_vector_or_image_graphics"))
    yield check(params["name"], has_data and nothing_forbidden and has_graphics,
                {"has_data": has_data, "no_forbid": nothing_forbidden, "has_graphics": has_graphics,
                 "snippet": text[:_SNIPPET]})


def _written(value: float) -> tuple[str, str]:
    """The two ways a sum may be printed: as a whole number or with two decimals, and in its shortest form."""
    whole = abs(value - round(value)) < WHOLE_TOLERANCE
    return (str(int(round(value))) if whole else f"{value:.2f}"), f"{value:g}"


def sums_on_label_lines(text: str, expected: Mapping[str, float], total_key: str, total_labels: list[str]) -> bool:
    """Whether every expected sum stands on a line with its label (thousands separators ignored)."""
    lines = [line.replace(",", "") for line in text.splitlines() if line.strip()]
    for key, value in expected.items():
        first, second = _written(value)
        labels = total_labels if key == total_key else (key,)
        if not any(any(label in line for label in labels) and (first in line or second in line) for line in lines):
            return False
    return True


def sums_in_label_order(text: str, expected: Mapping[str, float], total_key: str, total_labels: list[str]) -> bool:
    """Whether the text lists the labels and, apart from them, their sums in the same order, followed by the
    grand total: how a two-column table reads when its columns are extracted one after the other."""
    plain = text.replace(",", "")
    labels = [label for label in expected if label != total_key]
    order = sorted([(plain.find(label), label) for label in labels if plain.find(label) >= 0])
    if len(order) != len(labels):
        return False
    numbers = [float(number) for number in _NUMBER.findall(plain)]
    sums = [float(expected[label]) for _, label in order]
    total = float(expected[total_key])
    for start in range(max(0, len(numbers) - len(sums) + 1)):
        if all(abs(numbers[start + offset] - sums[offset]) < SUM_TOLERANCE for offset in range(len(sums))):
            total_named = any(label in plain for label in total_labels)
            total_listed = any(abs(number - total) < SUM_TOLERANCE for number in numbers[start + len(sums):])
            if total_named and total_listed:
                return True
    return False


@register("calc.pdf_sums")
def pdf_sums(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check, named by ``name``: the export's text pairs every label of ``expected_region_sums`` with its
    sum (on one line each, or as a column of labels followed by a column of sums) and contains none of
    ``forbidden_text``.
    Parameters: the workbook, ``pdf_path``, ``expected_region_sums``, ``total_key``, ``total_labels``,
    ``forbidden_text``, ``name``; optionally ``only_with_sheet``."""
    if not workbook(state, params).readable(params):
        return
    text = page_text(exported_pdf(state, params["pdf_path"]))
    if text is None:
        yield check(params["name"], False, NO_PAGES)
        return
    expected, total_key, total_labels = params["expected_region_sums"], params["total_key"], params["total_labels"]
    by_line = sums_on_label_lines(text, expected, total_key, total_labels)
    by_column = sums_in_label_order(text, expected, total_key, total_labels)
    nothing_forbidden = all(token not in text for token in params["forbidden_text"])
    yield check(params["name"], (by_line or by_column) and nothing_forbidden,
                {"row_paired": by_line, "col_ordered": by_column, "no_forbid": nothing_forbidden})
