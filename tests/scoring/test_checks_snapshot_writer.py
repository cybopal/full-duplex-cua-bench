"""Text document snapshots: an appended table, a page format with its PDF, a page reference."""
import copy

import pytest

from duplexcua.scoring.checks import snapshot_writer  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PATH = "/w/minutes.doc"
BASE = {"section": "app", "document": PATH}


def paragraph(text):
    return {"text": text, "style": "Body", "runs": [{"text": text, "bold": False}]}


def text_document(*texts):
    return {"kind": "writer", "body": [{"text": t} for t in texts], "paragraphs": [paragraph(t) for t in texts],
            "tables": [], "bookmarks": {}, "fields": [],
            "page": {"Width": 1000, "Height": 2000, "IsLandscape": False, "LeftMargin": 100, "RightMargin": 100,
                     "TopMargin": 100, "BottomMargin": 100},
            "extras": {"header": ""}}


def state(saved, original, files=None, live=None):
    opened = {"url": "file://" + PATH, "live": saved if live is None else live, "disk": saved, "modified": False}
    before = {"url": "file://" + PATH, "live": original, "disk": original, "modified": False}
    return {"app": {"documents": [opened], "files": files or {}},
            "initial": {"app": {"documents": [before], "files": {}}}}


def run(fn, params, *args, **kwargs):
    entry = {"fn": fn, "params": {**BASE, **params}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state(*args, **kwargs), [entry], "")["checks"]}


# --- table appended -------------------------------------------------------------------------------------------

TABLE = {"headers": ["Topic", "Lead"], "table_rows": 2, "table_columns": 2}


def with_table(original, cells=None, **table):
    saved = copy.deepcopy(original)
    cells = {"A1": "Topic", "B1": "Lead", "A2": "", "B2": ""} if cells is None else cells
    saved["tables"].append({"rows": 2, "cols": 2, "cells": cells, "repeat": True, "header_count": 1, **table})
    saved["body"] += [{"table": True}, {"text": ""}]
    saved["paragraphs"].append(paragraph(""))
    return saved


def test_table_appended():
    original = text_document("Intro", "Close")
    assert run("snapshot_writer.table_appended", TABLE, with_table(original), original) == {
        "saved_live_matches_disk": True, "table_dimensions_and_contents": True, "repeating_header": True,
        "table_at_end": True, "document_preserved": True, "source_preservation:" + PATH: True}


def test_table_headers_compare_as_text_and_other_cells_exactly():
    original = text_document("Intro")
    name = "table_dimensions_and_contents"
    def table(**cells):
        return with_table(original, {"A1": "Topic", "B1": "Lead", "A2": "", "B2": "", **cells})
    assert run("snapshot_writer.table_appended", TABLE, table(A1="topic "), original)[name] is True
    assert run("snapshot_writer.table_appended", TABLE, table(A1="Topics"), original)[name] is False
    assert run("snapshot_writer.table_appended", TABLE, table(B2=" "), original)[name] is False
    assert run("snapshot_writer.table_appended", TABLE, table(C1=""), original)[name] is False
    assert run("snapshot_writer.table_appended", TABLE, with_table(original, rows=3), original)[name] is False
    assert run("snapshot_writer.table_appended", TABLE, original, original)[name] is False


def test_table_header_repeat_position_and_preservation():
    original = text_document("Intro", "Close")
    checks = run("snapshot_writer.table_appended", TABLE, with_table(original, repeat=False), original)
    assert checks["repeating_header"] is False and checks["table_at_end"] is True
    checks = run("snapshot_writer.table_appended", TABLE, with_table(original, header_count=2), original)
    assert checks["repeating_header"] is False
    moved = with_table(original)
    moved["body"] = [moved["body"][0], {"table": True}, moved["body"][1]]
    checks = run("snapshot_writer.table_appended", TABLE, moved, original)
    assert checks["table_at_end"] is False and checks["document_preserved"] is False
    assert checks["source_preservation:" + PATH] is False
    edited = with_table(original)
    edited["paragraphs"][0]["style"] = "Title"
    checks = run("snapshot_writer.table_appended", TABLE, edited, original)
    assert checks["table_at_end"] is True and checks["document_preserved"] is False
    restyled = with_table(original)
    restyled["extras"]["header"] = "x"
    assert run("snapshot_writer.table_appended", TABLE, restyled, original)["document_preserved"] is False


def test_table_headers_must_fit_the_columns():
    original = text_document("Intro")
    for headers in (["Topic"], ["Topic", " "], "TL", ["Topic", 3]):
        with pytest.raises(ValueError):
            run("snapshot_writer.table_appended", {**TABLE, "headers": headers}, with_table(original), original)
    with pytest.raises(KeyError):
        run("snapshot_writer.table_appended", TABLE, {"kind": "writer"}, original)


# --- page format and PDF ------------------------------------------------------------------------------------------

PAGE = {"output": "/out/minutes.pdf", "page_check": "wide_page", "pdf_check": "pdf_wide",
        "page": {"landscape": True, "width": 2000, "height": 1000, "margin": 50, "tolerance": 5},
        "pdf_page": {"width": 56.7, "height": 28.3, "tolerance": 1}}


def turned(original, **page):
    saved = copy.deepcopy(original)
    saved["page"] = {"Width": 2000, "Height": 1000, "IsLandscape": True, "LeftMargin": 50, "RightMargin": 50,
                     "TopMargin": 50, "BottomMargin": 50, **page}
    return saved


def pdf(*pages, width=56.7, height=28.3):
    return {PAGE["output"]: {"type": "file", "pdf": [{"text": t, "width": width, "height": height} for t in pages]}}


def test_page_exported():
    original = text_document("Intro  one", "Close")
    assert run("snapshot_writer.page_exported", PAGE, turned(original), original, pdf("Intro one\n", "Close")) == {
        "saved_live_matches_disk": True, "wide_page": True, "document_preserved": True, "pdf_wide": True,
        "source_preservation:" + PATH: True}


def test_page_format_within_tolerance():
    original = text_document("Intro")
    files = pdf("Intro")
    within = turned(original, Width=2005, TopMargin=45)
    assert run("snapshot_writer.page_exported", PAGE, within, original, files)["wide_page"] is True
    for page in ({"Width": 2006}, {"Height": 994}, {"BottomMargin": 56}, {"IsLandscape": False}, {"IsLandscape": 1}):
        checks = run("snapshot_writer.page_exported", PAGE, turned(original, **page), original, files)
        assert checks["wide_page"] is False and checks["document_preserved"] is True
    edited = turned(original)
    edited["body"][0]["text"] = "Intro!"
    checks = run("snapshot_writer.page_exported", PAGE, edited, original, files)
    assert checks["document_preserved"] is False and checks["source_preservation:" + PATH] is False


def test_pdf_text_and_page_size():
    original = text_document("Intro", "Close")
    saved = turned(original)
    wider = pdf("Intro", "Close", width=57.6)
    assert run("snapshot_writer.page_exported", PAGE, saved, original, wider)["pdf_wide"] is True
    for files in (pdf("Intro"), pdf("Intro Close", width=57.7), pdf("Intro Close", height=27.3), pdf(), {}):
        assert run("snapshot_writer.page_exported", PAGE, saved, original, files)["pdf_wide"] is False
    with pytest.raises(KeyError):
        unsized = {PAGE["output"]: {"pdf": [{"text": "Intro Close"}]}}
        run("snapshot_writer.page_exported", PAGE, saved, original, unsized)
    with pytest.raises(KeyError):
        run("snapshot_writer.page_exported", PAGE, {"kind": "writer"}, original, pdf("Intro Close"))


# --- bookmark and page reference -----------------------------------------------------------------------------

REFERENCE = {"bookmark": "ReturnRules", "anchor_text": "Return rules", "reference_prefix": "Look at page"}


def referenced(original, mark="ReturnRules", spans="Return rules", gap=" ", shown="2", **field):
    saved = copy.deepcopy(original)
    saved["bookmarks"][mark] = spans
    saved["fields"].append({"SourceName": mark, "ReferenceFieldSource": 2, "ReferenceFieldPart": 0,
                            "prefix": "Look at page" + gap, "presentation": shown, **field})
    tail = "Look at page" + gap + shown
    saved["body"][-1]["text"] = tail
    saved["paragraphs"][-1]["text"] = tail
    saved["paragraphs"][-1]["runs"] = [{"text": "Look at page" + gap, "bold": False}, {"text": shown, "bold": False}]
    return saved


def reference_document():
    return text_document("Return rules", "Body", "Look at page")


def test_page_reference():
    original = reference_document()
    assert run("snapshot_writer.page_reference", REFERENCE, referenced(original), original) == {
        "saved_live_matches_disk": True, "bookmark_anchor": True, "automatic_page_reference": True,
        "document_preserved": True, "source_preservation:" + PATH: True}


def test_bookmark_name_and_anchor():
    original = reference_document()
    check = lambda saved: run("snapshot_writer.page_reference", REFERENCE, saved, original)  # noqa: E731
    assert check(referenced(original, mark="return rules"))["bookmark_anchor"] is True
    assert check(referenced(original, mark="Returns"))["bookmark_anchor"] is False
    assert check(referenced(original, spans="Body"))["bookmark_anchor"] is False
    collapsed = referenced(original, spans="")
    assert check(collapsed)["bookmark_anchor"] is False
    collapsed["bookmark_paragraphs"] = {"ReturnRules": "Return rules"}
    checks = check(collapsed)
    assert checks["bookmark_anchor"] is True and checks["document_preserved"] is True
    two = referenced(original)
    two["bookmarks"]["Other"] = "Body"
    assert check(two)["bookmark_anchor"] is False
    assert check(original) == {"saved_live_matches_disk": True, "bookmark_anchor": False,
                               "automatic_page_reference": False, "document_preserved": True,
                               "source_preservation:" + PATH: True}


def test_reference_field():
    original = reference_document()
    def check(saved):
        return run("snapshot_writer.page_reference", REFERENCE, saved, original)["automatic_page_reference"]
    assert check(referenced(original, ReferenceFieldPart=4)) is True
    assert check(referenced(original, gap="  ")) is True
    assert check(referenced(original, ReferenceFieldPart=1)) is False
    assert check(referenced(original, ReferenceFieldSource=1)) is False
    assert check(referenced(original, shown="two")) is False
    assert check(referenced(original, prefix="Body Look at page ")) is False
    assert check(referenced(original, SourceName="Other")) is False
    doubled = referenced(original)
    doubled["fields"].append({"SourceName": "x"})
    assert check(doubled) is False


def test_document_around_the_reference():
    original = reference_document()
    check = lambda saved: run("snapshot_writer.page_reference", REFERENCE, saved, original)  # noqa: E731
    assert check(referenced(original, gap=""))["document_preserved"] is True
    reworded = referenced(original)
    reworded["paragraphs"][1]["text"] = "Body!"
    checks = check(reworded)
    assert checks["document_preserved"] is False and checks["source_preservation:" + PATH] is False
    typed = referenced(original)
    typed["paragraphs"][-1]["runs"][0]["text"] = "Look at page: "
    assert check(typed)["document_preserved"] is False
    extra = referenced(original)
    extra["bookmark_paragraphs"] = {"ReturnRules": "Return rules", "Other": "Body"}
    assert check(extra)["document_preserved"] is False
    with pytest.raises(KeyError):
        blank = referenced(original)
        del blank["fields"][0]["presentation"]
        check(blank)
