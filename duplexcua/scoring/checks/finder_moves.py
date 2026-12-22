"""Checks on entries a file manager task moves: into a new folder, or to the trash after copying them.

The listings and the way an entry is named are described in ``finder_entries``. ``trash`` is the listing of
the trash, ``initial.trash`` the one taken before the trial.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .finder_entries import (INITIAL, entry_matches, initial_files, listing, new_root_name, same_identity,
                             tags_of)
from .registry import Check, check, register

TRASH = "trash"


@register("finder.moved_into_folder")
def moved_into_folder(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The files ``selected`` were moved from the top of the folder into the new folder ``destination``.

    ``destination_dir_exists``: the folder exists, untagged and unlocked; ``destination_exact_members``: its
    members are exactly ``selected``; per file ``source_removed_<file>``, ``moved_bytes_exact_<file>`` (content
    as in ``initial_hashes``, untagged, unlocked) and, when the initial listing holds the file,
    ``moved_same_identity_<file>``.

    Parameters: ``destination``, ``selected``, ``initial_hashes`` (``{file: sha256}``),
    ``literal_separator_names``.
    """
    files, before = listing(state, params), initial_files(state)
    folder = new_root_name(files, before, params["destination"], params["literal_separator_names"])
    selected, hashes = params["selected"], params["initial_hashes"]
    found = files.get(folder)
    yield check("destination_dir_exists", entry_matches(found, kind="dir", tags=set(), locked=False), found)
    prefix = folder + "/"
    members = sorted(key[len(prefix):] for key in files if key.startswith(prefix))
    yield check("destination_exact_members", members == sorted(selected),
                {"expected": sorted(selected), "actual": members})
    for name in selected:
        yield check(f"source_removed_{name}", name not in files, {"still_at_root": name in files})
        moved = files.get(f"{folder}/{name}")
        yield check(f"moved_bytes_exact_{name}",
                    entry_matches(moved, sha256=hashes[name], tags=set(), locked=False), moved)
        if name in before:
            yield check(f"moved_same_identity_{name}", same_identity(before[name], moved),
                        {"initial_ino": before[name].get("ino"), "final_ino": moved and moved.get("ino")})


def _initial_trash(state: Mapping[str, Any]) -> Any:
    before = state.get(INITIAL)
    return (before.get(TRASH) or {}) if isinstance(before, dict) else {}


def _trashed(trash: Any, before: Any, original: str, sha256: str) -> list[tuple[str, Any]]:
    """The trash entries that are ``original``: its content, untagged, unlocked and, when the initial listing
    holds the file, its identity."""
    matching = [(key, found) for key, found in trash.items()
                if entry_matches(found, sha256=sha256, tags=set(), locked=False)]
    if original in before:
        return [(key, found) for key, found in matching if same_identity(before[original], found)]
    return matching


@register("finder.copied_then_trashed")
def copied_then_trashed(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One file was copied to ``copy`` and the original moved to the trash.

    ``copy_check``: the copy has the content ``sha256``, untagged and unlocked; ``removed_check``: nothing is
    left at ``original``; ``trashed_check``: the trash holds the original; ``distinct_check`` (only when both
    the copy and a trashed original were found): the copy is another object than the trashed file.

    Parameters: ``original``, ``copy``, ``sha256`` and the four check names.
    """
    files, before = listing(state, params), initial_files(state)
    trash = state.get(TRASH) or {}
    original = params["original"]
    copied = files.get(params["copy"])
    yield check(params["copy_check"],
                entry_matches(copied, sha256=params["sha256"], tags=set(), locked=False), copied)
    yield check(params["removed_check"], original not in files, {"still_present": original in files})
    candidates = _trashed(trash, before, original, params["sha256"])
    detail = {"trash_keys": sorted(trash.keys())}
    if original in before:
        detail["initial_ino"] = before[original].get("ino")
    yield check(params["trashed_check"], len(candidates) >= 1, detail)
    trashed = candidates[0][1] if candidates else None
    if isinstance(copied, dict) and isinstance(trashed, dict):
        yield check(params["distinct_check"], not same_identity(copied, trashed))


@register("finder.trash_preserved")
def trash_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The trash holds what it held before plus the trashed originals, and nothing else.

    ``preexisting_trash_preserved`` (only when the trash was not empty before): every entry of the initial
    trash is still there with its content, tags and lock state; ``no_extra_trash_items`` (only when every
    original was found in the trash): the trash holds exactly the initial entries and the originals.

    Parameters: ``originals`` (``[{"path", "sha256"}]``).
    """
    before = initial_files(state)
    trash = state.get(TRASH) or {}
    initial_trash = _initial_trash(state)
    matched = set()
    for original in params["originals"]:
        candidates = _trashed(trash, before, original["path"], original["sha256"])
        if candidates:
            matched.add(candidates[0][0])
    if initial_trash:
        yield check("preexisting_trash_preserved", all(
            key in trash and entry_matches(trash[key], sha256=found.get("sha256"), tags=tags_of(found),
                                           locked=bool(found.get("locked")))
            for key, found in initial_trash.items() if isinstance(found, dict)))
    expected = set(initial_trash.keys()) | matched
    if len(matched) == len(params["originals"]):
        yield check("no_extra_trash_items", set(trash.keys()) == expected,
                    {"expected": sorted(expected), "actual": sorted(trash.keys())})
