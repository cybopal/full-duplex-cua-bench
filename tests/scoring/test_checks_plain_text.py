"""Plain text helpers: line breaks, file entries, encodings."""
import base64

import pytest

from duplexcua.scoring.checks.plain_text import file_bytes, file_text, unix_newlines, without_final_newline


def entry(raw: bytes) -> dict:
    return {"type": "file", "data": base64.b64encode(raw).decode()}


def test_line_breaks_are_unified_and_only_strings_are_text():
    assert unix_newlines("a\r\nb\rc\n") == "a\nb\nc\n"
    assert without_final_newline("a\n\n") == "a\n" and without_final_newline("a") == "a"
    with pytest.raises(ValueError):
        unix_newlines(None)


def test_file_text_reads_utf8_and_marked_utf16():
    assert file_text(entry("\ufeffone\r\ntwo".encode("utf-8"))) == "one\ntwo"
    assert file_text(entry("one".encode("utf-16"))) == "one"
    assert file_bytes(entry(b"\x00\x01")) == b"\x00\x01"


@pytest.mark.parametrize("raw", [b"{\\rtf1 x}", b"a\x00b"])
def test_rich_text_and_binary_content_are_not_plain_text(raw):
    with pytest.raises(ValueError):
        file_text(entry(raw))


def test_invalid_base64_is_an_error():
    with pytest.raises(Exception):
        file_bytes({"data": "not base64!"})
