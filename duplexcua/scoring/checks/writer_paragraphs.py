"""Paragraphs of a word processor document: their text, their signature, and the checks on them.

A paragraph is ``{"text", "plain_text", "style", "outline_level", "break_type", "list_id", "para_adjust",
"para_bottom_margin_100mm", "text_if_accepted", "text_if_rejected", "portions": [...]}``; a portion is
``{"type", "text", "char_height", "char_color", "hyperlink_url"}``. ``plain_text`` is the text without the
marks of footnotes and comments; a paragraph without it is read from its text portions.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal
from .declared_tiers import TEXT, DeclaredTiers
from .registry import Check, check, register
from .writer_colors import COLOR_FAMILIES
from .writer_documents import document_name, initial_document_at, task_document

TEXT_PORTION = "Text"
SOFT_PAGE_BREAK = "SoftPageBreak"
# Paragraph styles of a generated index (a table of contents is one).
INDEX_STYLE_PREFIXES = ("Contents", "Index")
HEIGHT_TOLERANCE = 0.05
MAX_REPORTED_DIFFERENCES = 5
_NO_COLOR = -1


def plain_text(paragraph: Mapping[str, Any]) -> str:
    """The paragraph's text without footnote and comment marks."""
    if "plain_text" in paragraph and paragraph["plain_text"] is not None:
        return str(paragraph["plain_text"])
    return "".join(portion.get("text", "") for portion in (paragraph.get("portions") or [])
                   if portion.get("type") == TEXT_PORTION)


def paragraphs(document: Mapping[str, Any]) -> Any:
    """The paragraphs of a document (empty when it lists none)."""
    return document.get("paragraphs") or []


def find_paragraph(document: Mapping[str, Any], text: str) -> Mapping[str, Any] | None:
    """The first paragraph whose text, with or without marks, is exactly ``text``."""
    for paragraph in paragraphs(document):
        if paragraph.get("text") == text or paragraph.get("plain_text") == text:
            return paragraph
    return None


def text_portions(paragraph: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The portions of a paragraph that hold text."""
    return [portion for portion in (paragraph.get("portions") or [])
            if portion.get("type") == TEXT_PORTION and portion.get("text")]


def formatted_runs(paragraph: Mapping[str, Any]) -> list[tuple[str, float, int, str]]:
    """``(text, character height, colour, link URL)`` per run of equally formatted text: neighbouring
    portions with the same three properties are one run, however the application split them."""
    runs: list[list[Any]] = []
    for portion in paragraph.get("portions") or []:
        kind = portion.get("type")
        if kind == SOFT_PAGE_BREAK:
            continue
        if kind != TEXT_PORTION or not portion.get("text"):
            continue
        text = str(portion.get("text") or "")
        height = round(float(portion.get("char_height") or 0.0), 2)
        color = int(portion.get("char_color") if portion.get("char_color") is not None else _NO_COLOR)
        link = str(portion.get("hyperlink_url") or "")
        if runs and runs[-1][1:] == [height, color, link]:
            runs[-1][0] += text
        else:
            runs.append([text, height, color, link])
    return [(run[0], run[1], run[2], run[3]) for run in runs]


def signature(paragraph: Mapping[str, Any]) -> dict[str, Any]:
    """Everything of a paragraph that an edit elsewhere must leave alone, by field name."""
    plain = plain_text(paragraph)
    accepted, rejected = paragraph.get("text_if_accepted"), paragraph.get("text_if_rejected")
    runs = formatted_runs(paragraph)
    return {
        "plain_text": plain,
        "text_if_accepted": str(accepted if accepted is not None else plain),
        "text_if_rejected": str(rejected if rejected is not None else plain),
        "style": str(paragraph.get("style") or ""),
        "outline_level": int(paragraph.get("outline_level") or 0),
        "break_type": str(paragraph.get("break_type") or "NONE"),
        "list_id": str(paragraph.get("list_id") or ""),
        "para_adjust": str(paragraph.get("para_adjust") or ""),
        "para_bottom_margin_100mm": int(paragraph.get("para_bottom_margin_100mm") or 0),
        "text_portions": runs,
        "char_colors": sorted({run[2] for run in runs}),
        "char_heights": sorted({run[1] for run in runs}),
    }


def index_lines(document: Any) -> set[str]:
    """The lines and titles of the document's generated indexes, stripped."""
    lines: set[str] = set()
    if not isinstance(document, dict):
        return lines
    for index in document.get("indexes") or []:
        for line in (index.get("text") or "").splitlines():
            if line.strip():
                lines.add(line.strip())
        title = (index.get("title") or "").strip()
        if title:
            lines.add(title)
    return lines


def in_index(paragraph: Mapping[str, Any], lines: set[str]) -> bool:
    """Whether a paragraph belongs to a generated index: by its style, or because it reads like a line of
    one."""
    if str(paragraph.get("style") or "").startswith(INDEX_STYLE_PREFIXES):
        return True
    return bool(lines) and (paragraph.get("text") or "").strip() in lines


def _body(document: Mapping[str, Any], ignore_indexes: bool) -> list:
    if not ignore_indexes:
        return list(paragraphs(document))
    lines = index_lines(document)
    return [paragraph for paragraph in paragraphs(document) if not in_index(paragraph, lines)]


def preserved(before: Mapping[str, Any] | None, after: Mapping[str, Any],
              editable: Mapping[str, Any], ignore_indexes: bool = False) -> tuple[bool, Any]:
    """Whether ``after`` has the paragraphs of ``before``, one for one with equal signatures.

    ``editable`` maps the text of a paragraph of ``before`` (with or without marks) to the signature fields
    that may differ in it. Without ``before`` there is nothing to compare and the answer is yes. The second
    value says why not: the first few differing paragraphs, or the two paragraph counts.
    """
    if before is None:
        return True, "no_initial_doc_baseline"
    old, new = _body(before, ignore_indexes), _body(after, ignore_indexes)
    if len(old) != len(new):
        return False, {"reason": "paragraph_count_changed", "initial": len(old), "final": len(new)}
    differences = []
    for position, (was, now) in enumerate(zip(old, new)):
        plain = plain_text(was)
        allowances = (editable.get(plain), editable.get(was.get("text")))
        expected, actual = signature(was), signature(now)
        for field in allowances[0] or allowances[1] or ():
            expected.pop(field, None)
            actual.pop(field, None)
        if expected != actual:
            differences.append({"index": position, "init_text": plain[:60], "init": expected, "final": actual})
            if len(differences) >= MAX_REPORTED_DIFFERENCES:
                break
    return not differences, differences or "all_other_paragraphs_preserved"


def _editable(before: Mapping[str, Any] | None, declared: list[Mapping[str, Any]]) -> dict[str, list[str]]:
    """``{initial paragraph text: fields}`` from the ``editable`` parameter (see ``paragraphs_preserved``)."""
    editable: dict[str, list[str]] = {}
    for entry in declared:
        if "text" in entry:
            editable[entry["text"]] = entry["fields"]
        elif before:
            for paragraph in paragraphs(before):
                if entry["containing"] in plain_text(paragraph):
                    editable[plain_text(paragraph)] = entry["fields"]
                    break
    return editable


@register("writer.paragraphs_equal")
def paragraphs_equal(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: the document's paragraphs are ``expected_paragraphs``, in order and with nothing between.

    A paragraph is compared verbatim unless ``text_tiers`` declares the text tier for the expected text.
    Parameters: the document, ``expected_paragraphs``, ``text_tiers``, ``name``. Raises when a paragraph has
    no ``text``.
    """
    document = task_document(state, params)
    if document is None:
        return
    tiers = DeclaredTiers(params)
    actual = [paragraph["text"] for paragraph in paragraphs(document)]
    expected = params["expected_paragraphs"]
    yield check(params["name"], len(actual) == len(expected) and all(
        text_equal(want, got, rules=MACOS_RULES) if tiers.tier(want) == TEXT else want == got
        for want, got in zip(expected, actual)), {"actual": actual})


@register("writer.paragraph_format")
def paragraph_format(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Character format of the one paragraph that reads ``paragraph`` (text tier).

    ``<height_check>``   every text portion of it has the character height ``char_height`` (points)
    ``<color_check>``    every text portion of it has a colour of the family ``color``

    Both fail when no paragraph or more than one reads so, or when it has no text portion.
    Parameters: the document, ``paragraph``, ``char_height``, ``height_check``, ``color``, ``color_check``.
    """
    document = task_document(state, params)
    if document is None:
        return
    matching = [paragraph for paragraph in paragraphs(document)
                if text_equal(params["paragraph"], plain_text(paragraph), rules=MACOS_RULES)]
    if len(matching) != 1:
        yield check(params["height_check"], False, "target para missing")
        yield check(params["color_check"], False, "target para missing")
        return
    portions = text_portions(matching[0])
    in_family = COLOR_FAMILIES[params["color"]]
    height = bool(portions) and all(
        abs(float(portion.get("char_height") or 0) - params["char_height"]) < HEIGHT_TOLERANCE
        for portion in portions)
    color = bool(portions) and all(in_family(portion.get("char_color")) for portion in portions)
    yield check(params["height_check"], height, portions)
    yield check(params["color_check"], color, portions)


@register("writer.paragraph_text")
def paragraph_text(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: the first paragraph that contains ``containing`` reads exactly ``expected_text``, and
    ``absent_text`` occurs nowhere in the document's body text.

    Parameters: the document, ``containing``, ``expected_text``, ``absent_text``, ``name``.
    """
    document = task_document(state, params)
    if document is None:
        return
    found = next((paragraph for paragraph in paragraphs(document)
                  if params["containing"] in plain_text(paragraph)), None)
    holds = (found is not None and plain_text(found) == params["expected_text"]
             and params["absent_text"] not in document.get("body_text", ""))
    yield check(params["name"], holds,
                {"expected": params["expected_text"], "actual": found and plain_text(found)})


@register("writer.paragraphs_preserved")
def paragraphs_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: the document has its initial paragraphs, each with its initial text, style, level,
    break, list, alignment, spacing and character format; holds when there is no initial document.

    ``editable`` lists the paragraphs the task edits: ``{"text": <initial text>, "fields": [...]}`` or
    ``{"containing": <part of the initial text>, "fields": [...]}`` (the first initial paragraph with that
    part), with the signature fields that may differ. ``ignore_indexes`` leaves the paragraphs of generated
    indexes out on both sides.
    Parameters: the document, ``editable``, ``ignore_indexes`` (optional), ``name``.
    """
    document = task_document(state, params)
    if document is None:
        return
    before = initial_document_at(state, document_name(params))
    holds, detail = preserved(before, document, _editable(before, params["editable"]),
                              bool(params.get("ignore_indexes")))
    yield check(params["name"], holds, detail)
