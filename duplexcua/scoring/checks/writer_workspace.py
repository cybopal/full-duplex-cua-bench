"""The files of a word processor task's working directory.

``workspace_files`` maps a file name to ``{"sha256", ...}``; the initial state has the same listing.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .registry import Check, check, register
from .writer_documents import names_document, task_document

PRESERVED_PREFIX = "preserved_"


@register("writer.workspace_preserved")
def workspace_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The files the task must leave alone are unchanged and no file was added.

    ``preserved_<file name>``      per entry of ``preserved_hashes`` (``{file name: SHA-256}``): the file
                                   is there with that digest
    ``no_extra_workspace_files``   only when an initial file listing was collected: every file was there
                                   initially

    When the parameters name the task's document (``source_path`` / ``source_file``) nothing is yielded
    unless it is open. Parameters: ``preserved_hashes``, optionally the document.
    """
    if names_document(params) and task_document(state, params) is None:
        return
    files: Any = state.get("workspace_files") or {}
    for name, digest in params["preserved_hashes"].items():
        entry = files.get(name)
        yield check(PRESERVED_PREFIX + name, isinstance(entry, dict) and entry.get("sha256") == digest,
                    {"expected": digest, "actual": entry.get("sha256") if isinstance(entry, dict) else None})
    initial = state.get("initial")
    before = (initial or {}).get("workspace_files") if isinstance(initial, dict) else None
    if isinstance(before, dict):
        extra = sorted(name for name in files.keys() if name not in before)
        yield check("no_extra_workspace_files", not extra, {"extra": extra})
