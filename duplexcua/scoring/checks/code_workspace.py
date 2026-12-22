"""Checks on the project folder of a code editor task.

``workspace_files`` maps a path relative to the project folder to ``{"sha256", "text"}``, ``workspace_dirs``
lists its folders; ``initial`` holds both as collected before the trial.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .registry import Check, check, register

WORKSPACE_FILES = "workspace_files"
WORKSPACE_DIRS = "workspace_dirs"
INITIAL = "initial"
_DETAIL_LIMIT = 8


def workspace_files(state: Mapping[str, Any]) -> Any:
    """The files of the project folder; empty when the state lists none."""
    return state.get(WORKSPACE_FILES) or {}


def file_text(state: Mapping[str, Any], path: str) -> str:
    """The text of the project file at ``path`` with Unix line ends; empty when there is no such file."""
    found = workspace_files(state).get(path) or {}
    return (found.get("text") or "").replace("\r\n", "\n")


@register("code.running")
def running(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the application whose facts are under the state key ``key`` reports that it is running."""
    facts = state.get(params["key"]) or {}
    yield check(params["name"], bool(facts.get("running")), facts)


@register("code.workspace_unchanged")
def workspace_unchanged(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The project folder is as it was, apart from the files the task edits or creates.

    When the initial state lists files: ``other_files_preserved`` (every initial file outside
    ``allowed_modified`` is there with its content) and ``no_extra_workspace_files`` (every new file is in
    ``allowed_new``). When both states list folders: ``no_extra_workspace_dirs``.

    Parameters: ``allowed_modified``, ``allowed_new`` (lists of paths).
    """
    files = workspace_files(state)
    before = state.get(INITIAL)
    initial = (before.get(WORKSPACE_FILES) or {}) if isinstance(before, dict) else {}
    may_change, may_appear = set(params["allowed_modified"]), set(params["allowed_new"])
    if initial:
        changed = []
        for path, original in initial.items():
            if path in may_change:
                continue
            current = files.get(path)
            if not isinstance(current, dict) or current.get("sha256") != original.get("sha256"):
                changed.append(path)
        yield check("other_files_preserved", not changed, {"modified_or_missing": changed[:_DETAIL_LIMIT]})
        extra = sorted(path for path in files if path not in initial and path not in may_appear)
        yield check("no_extra_workspace_files", not extra, {"extra": extra[:_DETAIL_LIMIT]})
    if (isinstance(before, dict) and isinstance(before.get(WORKSPACE_DIRS), list)
            and isinstance(state.get(WORKSPACE_DIRS), list)):
        extra_dirs = sorted(set(state[WORKSPACE_DIRS]) - set(before[WORKSPACE_DIRS]))
        yield check("no_extra_workspace_dirs", not extra_dirs, {"extra_dirs": extra_dirs[:_DETAIL_LIMIT]})
