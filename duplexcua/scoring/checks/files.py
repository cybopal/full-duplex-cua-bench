"""Checks that a trial left the collected files alone, apart from the files its task writes.

A section's ``files`` maps an absolute path to ``{"type", "sha256", "data", ...}``. Two files are the same when
all their fields but the inode and device numbers agree: saving a file again replaces it without changing it.
"""
from __future__ import annotations

from typing import Any, Iterable, Iterator, Mapping

from .registry import Check, check, register
from .sections import collected, initial_state

_IDENTITY_FIELDS = ("ino", "dev")


def same_file(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Whether two file entries agree in everything but the file's identity on disk."""
    return ({k: v for k, v in before.items() if k not in _IDENTITY_FIELDS}
            == {k: v for k, v in after.items() if k not in _IDENTITY_FIELDS})


def preservation_checks(files: Mapping[str, Any], before: Mapping[str, Any], allowed: Iterable[str],
                        preserved_check: str, extra_check: str) -> Iterator[Check]:
    """``preserved_check``: every initial file still exists and is the same unless it is in ``allowed``;
    ``extra_check``: every new file is in ``allowed``."""
    allowed = set(allowed)
    yield check(preserved_check, all(path in files and (path in allowed or same_file(entry, files[path]))
                                     for path, entry in before.items()))
    yield check(extra_check, not (set(files) - set(before) - allowed))


@register("files.preserved")
def preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Two checks, named by ``preserved_check`` and ``extra_check``: no initial file was removed or changed
    and no file was added, except the files the task writes.

    Parameters: ``section``; the two names; optionally ``output`` (one path) and ``exports``
    (``{label: path}``), the files the task writes. Raises when either state lists no files.
    """
    files = collected(state, params).data["files"]
    before = collected(initial_state(state), params).data["files"]
    allowed = set(params.get("exports", {}).values())
    if params.get("output"):
        allowed.add(params["output"])
    yield from preservation_checks(files, before, allowed, params["preserved_check"], params["extra_check"])


@register("files.exact_inventory")
def exact_inventory(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``exact_file_inventory``: the files are the initial ones plus the paths of ``expected_files``;
    ``all_non_target_files_preserved``: every initial file that is not one of those paths is the same.

    Parameters: ``section``, ``expected_files`` (``{path: ...}``, may be empty or absent).
    """
    files = collected(state, params).data["files"]
    before = collected(initial_state(state), params).data["files"]
    targets = params.get("expected_files", {})
    yield check("exact_file_inventory", set(files) == set(before) | set(targets))
    yield check("all_non_target_files_preserved",
                all(path in files and same_file(entry, files[path])
                    for path, entry in before.items() if path not in targets))
