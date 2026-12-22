"""Checks on the content of plain text files a task rewrites in place.

Contents are compared as bytes (``data`` of a collected file entry is base64).
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping

from .plain_text import file_bytes
from .registry import Check, check, register
from .sections import collected, initial_state

UNIX_TEXT_CHECK_PREFIX = "utf8_lf_exact:"
CONTENT_CHECK_PREFIX = "text_exact:"
_BYTE_ORDER_MARK = b"\xef\xbb\xbf"
_FILE = "file"


@register("text_files.unix_text")
def unix_text(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``utf8_lf_exact:<name>`` per file name of ``converted``, in that order: the file ``workspace/<name>``
    is UTF-8 without a byte order mark and without carriage returns, and its text is the initial text (read
    with or without a mark) with Windows line breaks turned into line feeds.

    Parameters: ``section``, ``workspace``, ``converted``. Raises when a file was not there initially or a
    content cannot be read.
    """
    files = collected(state, params).data.get("files", {})
    before = collected(initial_state(state), params).data.get("files", {})
    for name in params["converted"]:
        path = params["workspace"] + "/" + name
        entry = files.get(path, {})
        original = file_bytes(before[path])
        content = file_bytes(entry)
        expected = original.decode("utf-8-sig").replace("\r\n", "\n")
        yield check(UNIX_TEXT_CHECK_PREFIX + name, not content.startswith(_BYTE_ORDER_MARK)
                    and b"\r" not in content and content.decode("utf-8") == expected)


def in_scope(relative: str, scope: Mapping[str, Any]) -> bool:
    """Whether a path relative to the workspace is one of the files a replacement applies to: it starts with
    ``scope["prefix"]``, ends with ``scope["suffix"]`` and has no component listed in ``scope["excluded"]``."""
    return (relative.startswith(scope["prefix"]) and relative.endswith(scope["suffix"])
            and not any(part in PurePosixPath(relative).parts for part in scope["excluded"]))


@register("text_files.replaced")
def replaced(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``text_exact:<relative path>`` per initial file, in the order of the initial listing: a file in scope
    holds its initial content with every occurrence of ``find`` replaced by ``replacement``; any other file
    holds its initial content.

    Parameters: ``section``, ``workspace``, ``scope`` (``{"prefix", "suffix", "excluded"}``, see
    :func:`in_scope`), ``find``, ``replacement``. Raises when a content cannot be read or a file is gone.
    """
    files = collected(state, params).data.get("files", {})
    before = collected(initial_state(state), params).data.get("files", {})
    find, replacement = params["find"].encode(), params["replacement"].encode()
    for path, entry in before.items():
        if entry["type"] != _FILE:
            continue
        original = file_bytes(entry)
        relative = path.removeprefix(params["workspace"] + "/")
        wanted = original.replace(find, replacement) if in_scope(relative, params["scope"]) else original
        yield check(CONTENT_CHECK_PREFIX + relative, file_bytes(files.get(path, {})) == wanted)
