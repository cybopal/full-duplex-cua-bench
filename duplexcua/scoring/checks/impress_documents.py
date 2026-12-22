"""Finding the presentation a check is about in a collected Impress state.

The state lists the open documents under ``uno.documents`` (each ``{"url", "modified", "slides", ...}``), the
files of the task's directory under ``workspace_files`` (``{name: {"format", "sha256", "content_xml"}}``) and
the same, collected before the trial, under ``initial``.

A check names its document in one of two ways:

``source_path``                 the document at that path (or, without a directory, with that file name)
``copy_names`` (with optional ``workspace_dir``, ``copy_path``)
                                a copy saved under one of these names: the open document of the saved file,
                                else the one at ``copy_path``, else one with one of the names. ``source_path``
                                then names the document the copy was made from, and the initial state is only
                                consulted when the copy is open.

Checks about one slide name it by ``position`` (0-based). ``fail_when_closed`` and ``fail_without_slide`` make
such a check fail, rather than say nothing, when the document is not open or has no slide at the position.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .guest_files import url_file_name, url_is_path
from .registry import Check, check

SOURCE_PATH = "source_path"
COPY_NAMES = "copy_names"
COPY_PATH = "copy_path"
WORKSPACE_DIRECTORY = "workspace_dir"
POSITION = "position"
FAIL_WHEN_CLOSED = "fail_when_closed"
FAIL_WITHOUT_SLIDE = "fail_without_slide"


def find_document(state: Mapping[str, Any], path_or_name: str) -> Mapping[str, Any] | None:
    """The first open document at ``path_or_name``: a path is compared whole, a bare file name without case."""
    documents = (state.get("uno") or {}).get("documents") or []
    by_path = "/" in path_or_name or path_or_name.startswith("~")
    for document in documents:
        url = str(document.get("url") or "")
        if by_path:
            if url_is_path(url, path_or_name):
                return document
        elif url_file_name(url).lower() == path_or_name.lower():
            return document
    return None


def initial_document(state: Mapping[str, Any], path_or_name: str) -> Mapping[str, Any] | None:
    """The same document in the state collected before the trial; None without such a state."""
    before = state.get("initial")
    if not isinstance(before, dict):
        return None
    return find_document(before, path_or_name)


def workspace_files(state: Mapping[str, Any]) -> Any:
    """The files of the task's directory as collected."""
    return state.get("workspace_files") or {}


def copy_files(files: Iterable[Any], names: Iterable[str]) -> list[Any]:
    """The file names of ``files`` that are one of ``names`` in the name tier."""
    return [name for name in files if any(name_equal(wanted, name, rules=MACOS_RULES) for wanted in names)]


def copy_document(state: Mapping[str, Any], params: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The open document of the saved copy (see the module description)."""
    saved = copy_files(workspace_files(state), params[COPY_NAMES])
    document = None
    if saved and params.get(WORKSPACE_DIRECTORY):
        document = find_document(state, f"{params[WORKSPACE_DIRECTORY]}/{saved[0]}")
    if document is None and params.get(COPY_PATH):
        document = find_document(state, params[COPY_PATH])
    for name in params[COPY_NAMES]:
        if document is None:
            document = find_document(state, name)
    return document


def located(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Mapping | None, Mapping | None]:
    """``(document, the source document before the trial)`` for a check's parameters; either may be None."""
    if COPY_NAMES in params:
        document = copy_document(state, params)
        return document, (initial_document(state, params[SOURCE_PATH]) if document is not None else None)
    return find_document(state, params[SOURCE_PATH]), initial_document(state, params[SOURCE_PATH])


def positioned(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Mapping | None, Mapping | None, Any]:
    """``(document, initial document, the slide at ``position``)``; the slide is None when there is none."""
    document, before = located(state, params)
    slide = None
    if document is not None:
        slides = document.get("slides") or []
        if len(slides) > params[POSITION]:
            slide = slides[params[POSITION]]
    return document, before, slide


def failed_when_absent(params: Mapping[str, Any], document: Mapping | None, names: Iterable[str]) -> list[Check]:
    """The checks ``names`` as failed when the parameters ask for that; otherwise no check.

    Called for a document that is not open, or for an open one without the slide a check is about.
    """
    flag = FAIL_WHEN_CLOSED if document is None else FAIL_WITHOUT_SLIDE
    return [check(name, False) for name in names] if params.get(flag) else []
