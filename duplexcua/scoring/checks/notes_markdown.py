"""Markdown text of a note as the checks of a notes vault read it: lines, paragraphs, code removed."""
from __future__ import annotations

import re

_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n+")
_FENCED_CODE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE = re.compile(r"`[^`\n]+`")


def unix_line_breaks(text: str) -> str:
    """``text`` with every Windows line break written as ``\\n``."""
    return text.replace("\r\n", "\n")


def nonempty_lines(text: str) -> list[str]:
    """The lines that hold more than white space, each without trailing white space."""
    return [line.rstrip() for line in unix_line_breaks(text).splitlines() if line.strip()]


def paragraphs(text: str) -> list[str]:
    """The blocks separated by blank lines, each line without trailing white space."""
    return ["\n".join(line.rstrip() for line in block.splitlines())
            for block in _PARAGRAPH_BREAK.split(unix_line_breaks(text).strip())]


def without_code(text: str) -> str:
    """``text`` without fenced code blocks and inline code spans."""
    return _INLINE_CODE.sub("", _FENCED_CODE.sub("", text))
