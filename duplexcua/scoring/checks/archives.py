"""Checks on an archive a task creates from a folder.

A collected archive file has ``members``: ``{path inside the archive: {"type": "file" | "dir", "sha256"?}}``.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping

from .registry import Check, check, register
from .sections import collected, initial_state

_DIRECTORY = "dir"
_FILE = "file"


def expected_members(before: Mapping[str, Any], source: str) -> dict[str, dict[str, Any]]:
    """The members of an archive of the folder ``source`` as it was collected in ``before``: the folder's
    own name is the first component of every member path; files carry their digest."""
    prefix = PurePosixPath(source).name
    return {prefix + path[len(source):]: {"type": entry["type"],
                                         **({"sha256": entry["sha256"]} if entry["type"] == _FILE else {})}
            for path, entry in before.items() if path == source or path.startswith(source + "/")}


def _without_directories(members: Mapping[str, Any]) -> dict[str, Any]:
    return {path: entry for path, entry in members.items() if entry["type"] != _DIRECTORY}


@register("archives.packed")
def packed(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The folder ``source`` was packed into the archive ``output``.

    ``no_unrenamed_archive``   no archive is left under the name the system gives it (``source`` followed by
                               ``default_suffix``)
    ``zip_exact_tree``         the archive's files are exactly the initial files of the folder, with their
                               digests; directory members are optional but none is foreign

    Parameters: ``section``, ``source``, ``output``, ``default_suffix``.
    """
    files = collected(state, params).data.get("files", {})
    before = collected(initial_state(state), params).data.get("files", {})
    yield check("no_unrenamed_archive", params["source"] + params["default_suffix"] not in files)
    members = files.get(params["output"], {}).get("members", {})
    expected = expected_members(before, params["source"])
    yield check("zip_exact_tree", bool(members) and _without_directories(members) == _without_directories(expected)
                and all(path in expected for path, entry in members.items() if entry["type"] == _DIRECTORY))
