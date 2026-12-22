"""Checks on a vault of Markdown notes opened in an editor with tabs.

The section lists the editor's ``buffers`` (``[{"path", "live", "bar", "index"}]``, one per tab), its
``tab_count``, ``open_files``, ``visible_titles`` and the editor's own inventory ``vault_files`` (``{path
relative to the vault: file entry}``), next to the collected ``files``.

Condition registered here (for ``evidence.conditions``):

``vault_opened``   every check of ``vault.buffers_saved`` holds and the note ``initial_active`` (a path
                   relative to the vault) is one of the visible titles
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping

from .evidence import condition
from .plain_text import file_text, unix_newlines, without_final_newline
from .registry import Check, check, register
from .sections import Collected, collected

OUTPUT_CHECK_PREFIX = "exact_output:"
BUFFER_CHECK_PREFIX = "saved_buffer:"
# The editor's accessibility text carries zero width spaces that are not part of the note.
_EDITOR_ARTIFACT = "\u200b"
_TASK_MARKER = re.compile(r"^[-*+] \[([ xX])\] ")


def canonical_markdown(text: str) -> str:
    """The text with every task list marker written as ``- [ ]`` or ``- [x]`` and no final line break."""
    def marker(found: re.Match) -> str:
        return "- [" + ("x" if found[1].lower() == "x" else " ") + "] "
    return "\n".join(_TASK_MARKER.sub(marker, line) for line in without_final_newline(text).split("\n"))


def buffer_checks(data: Mapping[str, Any], params: Mapping[str, Any]) -> list[Check]:
    """The checks of ``vault.buffers_saved`` as a list (all of them, or an error)."""
    files = data["files"]
    rows = data.get("buffers")
    checks = [check("full_buffers_inventory", isinstance(rows, list) and bool(rows))]
    if not isinstance(rows, list):
        return checks
    for index, row in enumerate(rows):
        path = row.get("path")
        saved = path in files and files[path].get("type") == "file"
        if saved:
            on_disk = file_text(files[path])
            saved = unix_newlines(row.get("live")).replace(_EDITOR_ARTIFACT, "") == on_disk
        checks.append(check(BUFFER_CHECK_PREFIX + str(index) + ":" + str(path), saved))
    checks.append(check("all_tabs_audited",
                        type(data.get("tab_count")) is int and data["tab_count"] == len(rows)
                        and len({(row.get("bar"), row.get("index")) for row in rows}) == len(rows)))
    checks.append(check("open_paths_complete", set(data.get("open_files", [])) == {row.get("path") for row in rows}))
    vault = PurePosixPath(params["vault"])
    notes = {str(PurePosixPath(path).relative_to(vault)): entry for path, entry in files.items()
             if PurePosixPath(path).is_relative_to(vault) and entry.get("type") == "file"}
    checks.append(check("vault_files_complete", data.get("vault_files") == notes))
    return checks


@condition("vault_opened")
def _vault_is_opened(side: Collected, params: Mapping[str, Any]) -> bool:
    saved = all(item["ok"] for item in buffer_checks(side.data, params))
    return saved and PurePosixPath(params["initial_active"]).stem in side.data.get("visible_titles", [])


@register("vault.buffers_saved")
def buffers_saved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Every open note is saved and the editor's view of the vault is complete.

    ``full_buffers_inventory``        the editor lists at least one buffer (without a list, nothing follows)
    ``saved_buffer:<index>:<path>``   per buffer: its file exists and holds the text the editor shows
    ``all_tabs_audited``              one buffer per tab, each at its own position
    ``open_paths_complete``           the open files are the buffers' files
    ``vault_files_complete``          the editor's inventory is the collected files under ``vault``

    Parameters: ``section``, ``vault``. The checks are yielded together: a buffer or file that cannot be
    read as plain text raises before any of them.
    """
    yield from buffer_checks(collected(state, params).data, params)


@register("vault.exact_outputs")
def exact_outputs(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``exact_output:<path>`` per entry of ``expected_files`` (``{path: text}``, in its order): the file
    exists and holds that Markdown, task list markers in any of their spellings.

    Parameters: ``section``, ``expected_files``. Raises when a file is not plain text.
    """
    files = collected(state, params).data["files"]
    for path, text in params.get("expected_files", {}).items():
        yield check(OUTPUT_CHECK_PREFIX + path,
                    path in files and files[path].get("type") == "file"
                    and canonical_markdown(file_text(files[path])) == canonical_markdown(text))
