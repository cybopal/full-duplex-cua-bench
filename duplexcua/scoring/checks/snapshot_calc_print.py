"""Printing a spreadsheet: the repeated rows as a file keeps them, and the rows a PDF export shows.

A collected PDF is ``[{"text", "width", "height"}]`` per page. Text extraction may return a page row by row
or column by column, so the rows are compared as words: per page and over the whole file as multisets, and in
order within each of the columns whose values identify a row.
"""
from __future__ import annotations

import copy
from collections import Counter
from typing import Any, Mapping

from .snapshot_documents import Finding, finding, single_spaced
from .snapshot_sheets import column_index

PRINTED_ROWS = "pdf_full_rows_repeated_header"
_SPREADSHEET = "calc"
_RANGE_LENGTH = 5


def title_rows_only(snapshot: Any) -> Any:
    """A copy of a spreadsheet snapshot in which the repeated rows of each sheet span no columns: repeated
    rows are whole rows, and the file format does not keep a column span. Anything else is copied as it is."""
    snapshot = copy.deepcopy(snapshot)
    if not isinstance(snapshot, dict) or snapshot.get("kind") != _SPREADSHEET:
        return snapshot
    for sheet in snapshot.get("sheets", []):
        rows = sheet.get("title_rows")
        if (isinstance(rows, list) and len(rows) == _RANGE_LENGTH and all(type(v) is int and v >= 0 for v in rows)
                and rows[1] <= rows[3] and rows[2] <= rows[4]):
            sheet["title_rows"] = [rows[0], 0, rows[2], 0, rows[4]]
    return snapshot


def printed_rows_audit(pages: Any, sheet: Mapping[str, Any], params: Mapping[str, Any]) -> Finding:
    """``pdf_full_rows_repeated_header``: the PDF pages show the rows of ``print_range`` of ``sheet``.

    The first row of the range is the header. It holds when there are at least ``min_pdf_pages`` pages, every
    page has the header's words, the words of the file are those of all rows plus one header per page, and
    the pages take the rows in order: a page holds as many rows as it has values of the first of
    ``key_columns``, exactly the words of those rows and the header, and the values of each key column in
    row order. Raises when a page has no text or a cell of the range is missing.
    """
    _, first_column, first_row, last_column, last_row = params["print_range"]
    columns = range(first_column, last_column + 1)
    data_rows = range(first_row + 1, last_row + 1)

    def text(column: int, row: int) -> str:
        return sheet["cells"].get(f"{column},{row}")["text"]
    joined = single_spaced(" ".join(page["text"] for page in pages))
    header = " ".join(text(column, first_row) for column in columns)
    rows = [" ".join(text(column, row) for column in columns) for row in data_rows]
    header_words, actual = Counter(header.split()), Counter(joined.split())
    expected = Counter(" ".join(rows).split())
    for _ in pages:
        expected.update(header_words)
    keyed = [[text(column_index(letters), row) for row in data_rows] for letters in params["key_columns"]]
    done, ordered = 0, True
    for page in pages:
        words = page["text"].split()
        count = sum(words.count(value) for value in keyed[0])
        stop = done + count
        if not count or stop > len(rows):
            ordered = False
            break
        ordered &= Counter(words) == Counter((header + " " + " ".join(rows[done:stop])).split())
        for values in keyed:
            vocabulary = set(values)
            ordered &= [word for word in words if word in vocabulary] == values[done:stop]
        done = stop
    return finding(PRINTED_ROWS,
                   len(pages) >= params["min_pdf_pages"]
                   and all(not (header_words - Counter(page["text"].split())) for page in pages)
                   and actual == expected and ordered and done == len(rows))
