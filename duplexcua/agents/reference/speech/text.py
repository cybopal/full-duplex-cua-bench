"""Text rules of sentence-streamed speech: how a reply is cut into synthesis requests."""
from __future__ import annotations

import re

_SENTENCE_END = "。！？!?；;\n"
_CLOSERS = "。！？!?；;”’\"'）)》」』…"
_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_SPEAKABLE = re.compile(r"[\w㐀-䶿一-鿿]")
_CLAUSE = re.compile(r"[，；]|[,;](?=\s)")
_WORD = re.compile(r"[A-Za-z0-9]+")
# A first sentence longer than this (CJK characters, else words) is cut after its first clause boundary that
# closes a phrase of at least the minimum, so that the first audio comes sooner.
FIRST_CHUNK_CJK, FIRST_CHUNK_WORDS = 20, 12
FIRST_CLAUSE_MIN_CJK, FIRST_CLAUSE_MIN_WORDS = 6, 4


def speakable(text: str) -> bool:
    """Whether ``text`` has anything to pronounce."""
    return bool(_SPEAKABLE.search(text))


def speech_language(text: str) -> str:
    """``"Chinese"`` if the text has CJK characters, else ``"English"``."""
    return "Chinese" if _CJK.search(text) else "English"


def sentences(text: str) -> list[str]:
    """``text`` cut after sentence-ending punctuation (closing quotes stay with their sentence). The pieces
    joined give the text back."""
    out, current, end = [], "", False
    for i, ch in enumerate(text):
        current += ch
        following = text[i + 1] if i + 1 < len(text) else ""
        end = (ch in _SENTENCE_END or (ch == "." and (not following or following.isspace()))
               or (end and ch in _CLOSERS))
        if end and following not in _CLOSERS:
            out.append(current)
            current = ""
    if current:
        out.append(current)
    merged: list[str] = []
    for piece in out:  # whitespace or punctuation alone goes with the sentence before it
        if merged and not speakable(piece):
            merged[-1] += piece
        else:
            merged.append(piece)
    return merged


def _size(text: str) -> tuple[int, int]:
    """``(CJK characters, size)``: the size is the CJK count, or the word count when there are none."""
    cjk = len(_CJK.findall(text))
    return cjk, (cjk if cjk else len(_WORD.findall(text)))


def speech_chunks(content: str) -> list[str]:
    """The synthesis units of a reply: its sentences, the first one cut after its first clause when it is long
    (module constants). The units joined give the text back."""
    parts = sentences(content)
    if not parts:
        return parts
    head = parts[0]
    cjk, n = _size(head)
    if n <= (FIRST_CHUNK_CJK if cjk else FIRST_CHUNK_WORDS):
        return parts
    for m in _CLAUSE.finditer(head):
        a, b = head[:m.end()], head[m.end():]
        a_cjk, a_n = _size(a)
        if a_n >= (FIRST_CLAUSE_MIN_CJK if a_cjk else FIRST_CLAUSE_MIN_WORDS) and speakable(b):
            return [a, b] + parts[1:]
    return parts
