"""Checks on the documents of a plain text editor.

The section lists ``documents``: ``[{"path", "live", "disk"}]`` with the text the editor shows and the text of
the file it was last saved to, next to the collected ``files``.

Conditions registered here (for ``evidence.conditions``):

``source_document_open``   exactly one open document is the file ``source`` and shows ``source_text``
``documents_saved``        at least one document is open and each shows exactly what its file holds
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .declared_tiers import DeclaredTiers
from .evidence import condition
from .files import preservation_checks
from .plain_text import file_text, unix_newlines, without_final_newline
from .registry import Check, check, register
from .sections import Collected, collected_records, initial_state

OTHER_DOCUMENT_PREFIX = "non_target_open_document:"


def _saved(document: Mapping[str, Any], files: Mapping[str, Any]) -> bool:
    """Whether the editor shows what the document's file holds."""
    return (unix_newlines(document["live"]) == unix_newlines(document["disk"])
            == file_text(files[document["path"]]))


@condition("source_document_open")
def _source_document_is_open(side: Collected, params: Mapping[str, Any]) -> bool:
    documents = [d for d in side.data.get("documents", []) if d.get("path") == params["source"]]
    return (len(documents) == 1
            and without_final_newline(documents[0]["live"]) == without_final_newline(params["source_text"]))


@condition("documents_saved")
def _documents_are_saved(side: Collected, params: Mapping[str, Any]) -> bool:
    documents, files = side.data.get("documents", []), side.data.get("files", {})
    return bool(documents) and all(d.get("path") in files and d.get("disk") is not None and _saved(d, files)
                                   for d in documents)


@register("documents.saved_text")
def saved_text(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The task's text was saved as a plain text file, and nothing else was touched.

    A document *carries the text* when its saved text is ``expected_text`` (lines that were not in
    ``source_text`` may match within their declared tier), the editor shows exactly what the file holds, and
    the file is ``source`` or did not exist before. With ``output`` only a document at that path counts.

    ``saved_full_plain_text``              some document carries the text: the one at ``output``, or else
                                           at most one besides ``source``
    ``original_preserved``                 only when ``source`` still exists and does not carry the text:
                                           its content is unchanged
    ``non_target_open_document:<path>``    per other open document: it shows what it showed initially or,
                                           when it was opened during the trial, an unchanged initial file
    ``non_target_files``, ``no_extra_files``
                                           as ``files.preserved``, the files that carry the text excepted

    Parameters: ``section``, ``source``, ``source_text``, ``expected_text``, ``output`` (may be null),
    ``text_tiers``. Raises when a document or a file cannot be read as plain text.
    """
    data = collected_records(state, params).data
    before = collected_records(initial_state(state), params).data
    files, initial_files = data["files"], before["files"]
    source, output = params.get("source"), params.get("output")
    tiers = DeclaredTiers(params)
    original_text = without_final_newline(params.get("source_text", ""))
    carrying = [d for d in data.get("documents", [])
                if d.get("disk") is not None
                and tiers.lines_equal(without_final_newline(d["disk"]), params["expected_text"], original_text)
                and d["path"] in files and _saved(d, files)
                and (d["path"] == source or d["path"] not in initial_files)]
    if output:
        carrying = [d for d in carrying if d["path"] == output]
    paths = {d["path"] for d in carrying}
    yield check("saved_full_plain_text", bool(paths) and (paths == {output} if output else len(paths - {source}) <= 1))
    if source not in paths and source in files:
        yield check("original_preserved", files[source]["sha256"] == initial_files[source]["sha256"])
    initial_documents = {d["path"]: d for d in before.get("documents", [])}
    for document in data.get("documents", []):
        path = document["path"]
        if path in paths:
            continue
        earlier = initial_documents.get(path)
        if earlier is not None:
            preserved = unix_newlines(document["live"]) == unix_newlines(earlier["live"])
        else:
            preserved = (path in initial_files and document.get("disk") is not None
                         and unix_newlines(document["live"]) == unix_newlines(document["disk"])
                         == file_text(initial_files[path]))
        # Concatenation on purpose: a path that is not a string is an unreadable state.
        yield check(OTHER_DOCUMENT_PREFIX + path, preserved)
    yield from preservation_checks(files, initial_files, paths, "non_target_files", "no_extra_files")
