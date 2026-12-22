"""Files collected in addition to what the base task collects.

A card may ask for further files (``macos.extra_collect``). They are stored apart from the task's own state, as
``validation_extra``: ``{"collect_ok", <section>: {absolute path: record}, ...}`` with the sections of the task's
state (``pdfs``, ``extra_files``). A file a check cannot find there is missing evidence, not a proven failure:
nothing says that the collection looked for it.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Iterable, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .registry import Check, check

EXTRA_COLLECTION = "validation_extra"


def extra_record(state: Mapping[str, Any], section: str, expected_path: str, *,
                 literal_separators: bool = False) -> Mapping[str, Any] | None:
    """The record of the one additionally collected file in the folder of ``expected_path`` whose name equals
    the expected one in the name tier; ``None`` when none or several qualify or the collection failed."""
    extra = state.get(EXTRA_COLLECTION) or {}
    records = extra.get(section) if extra.get("collect_ok") is True else None
    if not isinstance(records, dict):
        return None
    wanted = PurePosixPath(expected_path)
    found = [record for path, record in records.items()
             if PurePosixPath(path).parent == wanted.parent and isinstance(record, dict)
             and name_equal(wanted.name, PurePosixPath(path).name, rules=MACOS_RULES,
                            literal_separators=literal_separators)]
    return found[0] if len(found) == 1 else None


def not_collected(names: Iterable[str], expected_path: str) -> list[Check]:
    """The checks ``names``, failed for lack of evidence about the file ``expected_path``."""
    return [{**check(name, False, {"file": expected_path, "reason": "not in the additional collection"}),
             "evidence_missing": True} for name in names]
