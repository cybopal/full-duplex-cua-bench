"""PDF files as a collected state records them.

``state["pdfs"]`` maps an absolute path to the record of one PDF file::

    {"exists", "size", "sha256", "is_pdf_header", "page_count", "has_vector_or_image_graphics",
     "pages": [{"text", "rotation", "annotations": [{"subtype", "contents", "selected_text", "color_rgb",
                                                     "is_<colour>"}], "has_color_graphics", "raster"}]}

``state["initial"]["pdfs"]`` holds the same records as collected before the trial. Page numbers in check
parameters count from 1. A record or a page that is present but is not a mapping is an unreadable state: the
helpers below raise on it rather than report a failed check.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal

PDFS = "pdfs"
INITIAL = "initial"
FULL_TURN = 360


def current(state: Mapping[str, Any], path: str) -> Any:
    """The record collected for the PDF at ``path``; ``None`` when there is none."""
    return (state.get(PDFS) or {}).get(path)


def initial(state: Mapping[str, Any], path: str) -> Any:
    """The record of the PDF at ``path`` as collected before the trial; ``None`` when there is none."""
    before = state.get(INITIAL)
    if not isinstance(before, dict):
        return None
    return (before.get(PDFS) or {}).get(path)


def created(state: Mapping[str, Any], path: str) -> Any:
    """The record of the PDF a trial was asked to create at ``path``.

    That is the record at exactly ``path`` or, when there is none, the only PDF in the same folder that did
    not exist before the trial and whose file name equals the wanted one in the name tier. ``None`` when no
    file or more than one file qualifies.
    """
    records = state.get(PDFS) or {}
    if path in records:
        return records[path]
    known = set((state.get(INITIAL) or {}).get(PDFS) or {})
    wanted = PurePosixPath(path)
    matches = [record for other, record in records.items()
               if other not in known and PurePosixPath(other).parent == wanted.parent
               and name_equal(wanted.name, PurePosixPath(other).name, rules=MACOS_RULES)]
    return matches[0] if len(matches) == 1 else None


def single_spaced(text: str | None) -> str:
    """``text`` with every run of white space written as one space and none at either end."""
    return " ".join((text or "").split())


def page_text(page: Mapping[str, Any]) -> str:
    """The text of a page, single-spaced."""
    return single_spaced(page.get("text") or "")


def rotation(page: Mapping[str, Any]) -> int:
    """The rotation of a page in degrees, from 0 up to (not including) a full turn."""
    return int(page.get("rotation", 0)) % FULL_TURN


def has_pages(record: Any, count: int) -> bool:
    """Whether ``record`` is a PDF record that lists exactly ``count`` pages."""
    return isinstance(record, dict) and len(record.get("pages") or []) == count


def is_document(record: Any, page_count: int) -> bool:
    """Whether ``record`` is a file that starts as a PDF does and declares ``page_count`` pages."""
    return isinstance(record, dict) and record.get("is_pdf_header") is True and record.get("page_count") == page_count


def declared_page_count(record: Any) -> Any:
    """The page count a record declares, as supporting detail; a missing record is returned as it is."""
    return record and record.get("page_count")


def original(before: Any, now: Any, last_page: int) -> Any:
    """The record to read a file's original pages from: ``before`` (collected before the trial) when it is a
    record that reaches ``last_page``, else ``now``."""
    if isinstance(before, dict) and len(before.get("pages") or []) >= last_page:
        return before
    return now
