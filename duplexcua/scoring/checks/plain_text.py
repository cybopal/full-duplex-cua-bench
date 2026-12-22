"""Plain text as an editor shows it and as a collected file holds it."""
from __future__ import annotations

import base64
from typing import Any, Mapping

_UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")
_RICH_TEXT_PREFIX = "{\\rtf"


def unix_newlines(text: Any) -> str:
    """``text`` with every line break written as ``\\n``; anything but a string is an error."""
    if not isinstance(text, str):
        raise ValueError("missing text")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def without_final_newline(text: Any) -> str:
    """``unix_newlines`` without one trailing line break."""
    text = unix_newlines(text)
    return text[:-1] if text.endswith("\n") else text


def file_bytes(entry: Mapping[str, Any]) -> bytes:
    """The content of a collected file entry (``data`` is base64)."""
    return base64.b64decode(entry["data"], validate=True)


def decoded(raw: bytes) -> str:
    """Text of a file that is UTF-16 with a byte order mark, or UTF-8."""
    return raw.decode("utf-16" if raw.startswith(_UTF16_MARKS) else "utf-8-sig")


def file_text(entry: Mapping[str, Any]) -> str:
    """The text of a collected plain text file; rich text or binary content is an error."""
    text = decoded(file_bytes(entry))
    if text.startswith(_RICH_TEXT_PREFIX) or "\0" in text:
        raise ValueError("not plain text")
    return unix_newlines(text)
