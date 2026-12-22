"""Checks that a trial left the files next to its PDFs alone.

``state["extra_files"]`` and ``state["pdfs"]`` map a path to a record with the file's ``sha256``;
``state["desktop_files"]`` lists the names on the desktop, as does ``state["initial"]["desktop_files"]`` for
the time before the trial.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .pdf_records import INITIAL, PDFS
from .registry import Check, check, register

EXTRA_FILES = "extra_files"
DESKTOP_FILES = "desktop_files"
MAX_REPORTED = 5


def _digest(state: Mapping[str, Any], path: str) -> Any:
    extra = state.get(EXTRA_FILES) or {}
    records = state.get(PDFS) or {}
    if path in extra and isinstance(extra[path], dict):
        return extra[path].get("sha256")
    if path in records and isinstance(records[path], dict):
        return records[path].get("sha256")
    return None


def unexpected_names(now: list, before: list, allowed: list[str]) -> list:
    """The names of ``now`` that are neither in ``before`` nor the one new name that equals, in the name
    tier, a name of ``allowed``. Two new names that both equal an allowed one are both unexpected."""
    new = set(now) - set(before)
    expected = set()
    for wanted in allowed:
        hits = [name for name in new if name_equal(wanted, name, rules=MACOS_RULES)]
        if len(hits) == 1:
            expected.add(hits[0])
    return sorted(new - expected)


@register("pdf.files_preserved")
def files_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``preserved:<file name>`` per file of ``preserved_hashes`` (``{path: sha256}``): the file has that
    digest; then ``no_extra_desktop_files``: nothing new is on the desktop but the files the task creates.

    Parameters: ``preserved_hashes``; optionally ``new_desktop_files``, the names the task creates. The second
    check is only made when both the state and the initial state list the desktop.
    """
    for path, digest in params["preserved_hashes"].items():
        actual = _digest(state, path)
        yield check("preserved:" + path.rsplit("/", 1)[-1], actual == digest, {"expected": digest, "actual": actual})
    before = state.get(INITIAL)
    if (isinstance(before, dict) and isinstance(before.get(DESKTOP_FILES), list)
            and isinstance(state.get(DESKTOP_FILES), list)):
        extra = unexpected_names(state[DESKTOP_FILES], before[DESKTOP_FILES], params.get("new_desktop_files", []))
        yield check("no_extra_desktop_files", not extra, {"extra": extra[:MAX_REPORTED]})
