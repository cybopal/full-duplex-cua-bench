"""The open documents of a collected word processor state, and the checks on a document as a whole.

The state lists what the office suite reported under ``uno``: ``{"ok", "error", "documents": [...]}``. A
document has a ``url`` (a ``file://`` URL, empty for a document never saved), ``modified``, ``paragraphs``,
``page_styles``, ``footnotes``, ``comments``, ``redlines``, ``indexes`` and counts. The state collected before
the trial lies under ``initial`` in the same form.

A task names its document by ``source_path`` (a full path) or, without one, by ``source_file`` (a file name).
A document-scoped check yields nothing when that document is not open: ``writer.document_open`` reports it.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .guest_files import url_file_name, url_is_path
from .registry import Check, check, register

DOCUMENT_PATH = "source_path"
DOCUMENT_NAME = "source_file"


def is_document(document: Mapping[str, Any], path_or_name: str) -> bool:
    """Whether an open document is the file ``path_or_name``: compared as a path when it is one (it has a
    ``/`` or starts with ``~``), else by file name."""
    url = document.get("url", "")
    if "/" in path_or_name or path_or_name.startswith("~"):
        return url_is_path(url, path_or_name)
    return url_file_name(url) == path_or_name


def open_documents(state: Mapping[str, Any]) -> Any:
    """The documents the office suite reported (empty when it reported none)."""
    return (state.get("uno") or {}).get("documents") or []


def document_at(state: Mapping[str, Any], path_or_name: str) -> Mapping[str, Any] | None:
    """The first open document that is the file ``path_or_name``."""
    for document in open_documents(state):
        if is_document(document, path_or_name):
            return document
    return None


def initial_document_at(state: Mapping[str, Any], path_or_name: str) -> Mapping[str, Any] | None:
    """The same document in the state collected before the trial; None without such a state."""
    initial = state.get("initial")
    if not isinstance(initial, dict):
        return None
    return document_at(initial, path_or_name)


def document_name(params: Mapping[str, Any]) -> str:
    """The path or file name of the task's document."""
    return params.get(DOCUMENT_PATH) or params[DOCUMENT_NAME]


def task_document(state: Mapping[str, Any], params: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The task's document in the final state; None when it is not open."""
    return document_at(state, document_name(params))


def names_document(params: Mapping[str, Any]) -> bool:
    """Whether the parameters name a task document at all."""
    return DOCUMENT_PATH in params or DOCUMENT_NAME in params


@register("writer.observed")
def observed(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``uno_observed``: the office suite answered when the state was collected."""
    report = state.get("uno") or {}
    yield check("uno_observed", bool(report.get("ok")), report.get("error"))


@register("writer.document_open")
def document_open(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``doc_open``: the task's document is open.

    Parameters: ``source_path`` or ``source_file``. Raises when the document list of the final or of the
    initial state cannot be read.
    """
    name = document_name(params)
    document = document_at(state, name)
    initial_document_at(state, name)
    yield check("doc_open", document is not None, name)


@register("writer.document_unmodified")
def document_unmodified(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: the open document at ``guide_path`` has no unsaved change; nothing when it is not open.

    Parameters: ``guide_path`` (a document the task must leave alone), ``name``.
    """
    document = document_at(state, params["guide_path"])
    if document is not None:
        yield check(params["name"], not document.get("modified"), document.get("modified"))
