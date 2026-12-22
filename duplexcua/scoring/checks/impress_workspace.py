"""Checks that a trial left the files around a presentation alone.

``workspace_files`` lists the files of the task's directory by name, ``extra_files`` further files by path;
both give a ``sha256`` per file.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .impress_documents import COPY_NAMES, copy_files, workspace_files
from .registry import Check, check, register


@register("impress.workspace_preserved")
def workspace_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``preserved:<name>`` per entry of ``preserved_hashes`` (``{name or path: sha256}``): the file has that
    digest. ``no_extra_workspace_files``: the directory holds no file it did not hold before the trial, apart
    from the copies named by ``copy_names``; only emitted when the initial state lists the directory.
    """
    files = workspace_files(state)
    others = state.get("extra_files") or {}
    for name, digest in params["preserved_hashes"].items():
        if name in files:
            actual = (files.get(name) or {}).get("sha256")
        elif name in others:
            actual = (others.get(name) or {}).get("sha256")
        else:
            actual = None
        yield check(f"preserved:{name}", actual == digest, actual)
    before = state.get("initial")
    earlier = (before or {}).get("workspace_files") if isinstance(before, dict) else None
    if isinstance(earlier, dict):
        allowed = set(earlier.keys()) | set(copy_files(files, params.get(COPY_NAMES, ())))
        extra = sorted(name for name in files.keys() if name not in allowed)
        yield check("no_extra_workspace_files", not extra, {"extra": extra})
