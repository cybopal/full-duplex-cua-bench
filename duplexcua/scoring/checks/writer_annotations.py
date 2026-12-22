"""Footnotes, links, tracked changes and comments of a word processor document.

``footnotes``: ``[{"text", "anchor_paragraph", "at_paragraph_end", "prefix_text"}]`` (``prefix_text`` is the
paragraph text before the footnote's mark); ``redlines``: the tracked changes still pending,
``[{"type", "text", "paragraph_text"}]``; ``comments``: ``[{"content", "anchor_text"}]``. Links are character
properties of the text portions (``hyperlink_url``).
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal
from .registry import Check, check, register
from .writer_documents import document_name, initial_document_at, task_document
from .writer_paragraphs import TEXT_PORTION, paragraphs, plain_text


def _linked_runs(paragraph: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``(text, URL)`` per link of a paragraph."""
    runs: list[tuple[str, str]] = []
    url, text = "", ""
    for portion in paragraph.get("portions") or []:
        is_text = portion.get("type") == TEXT_PORTION
        portion_url = str(portion.get("hyperlink_url") or "") if is_text else ""
        if portion_url and portion_url == url:
            text += str(portion.get("text") or "")
            continue
        if url:
            runs.append((text, url))
        url, text = portion_url, (str(portion.get("text") or "") if portion_url else "")
    if url:
        runs.append((text, url))
    return runs


def links(document: Mapping[str, Any]) -> list[dict[str, str]]:
    """``{"para", "text", "url"}`` per link of the document: neighbouring text portions of a paragraph with
    the same link URL are one link, however the application split them; anything else between two portions
    ends a link."""
    return [{"para": plain_text(paragraph), "text": text, "url": url}
            for paragraph in paragraphs(document) for text, url in _linked_runs(paragraph)]


@register("writer.footnote_added")
def footnote_added(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A footnote was added and the one that was there was kept.

    ``<added_check>``   some footnote reads ``footnote_text`` (text tier), is anchored in a paragraph that
                        contains ``anchor_paragraph``, at that paragraph's end
    ``<kept_check>``    some footnote reads ``kept_footnote_text`` and follows the text that the first
                        initial footnote followed (when that is known), and the document has
                        ``footnote_count`` footnotes

    Parameters: the document, ``footnote_text``, ``anchor_paragraph``, ``kept_footnote_text``,
    ``footnote_count``, ``added_check``, ``kept_check``.
    """
    document = task_document(state, params)
    if document is None:
        return
    before = initial_document_at(state, document_name(params))
    footnotes = document.get("footnotes") or []
    added = any(text_equal(params["footnote_text"], footnote.get("text", "").strip(), rules=MACOS_RULES)
                and params["anchor_paragraph"] in footnote.get("anchor_paragraph", "")
                and footnote.get("at_paragraph_end") is True
                for footnote in footnotes)
    prefix = ""
    if before and (before.get("footnotes") or []):
        prefix = before["footnotes"][0].get("prefix_text", "")
    kept = any(footnote.get("text", "").strip() == params["kept_footnote_text"]
               and (not prefix or footnote.get("prefix_text") == prefix)
               for footnote in footnotes)
    yield check(params["added_check"], added, footnotes)
    yield check(params["kept_check"], kept and len(footnotes) == params["footnote_count"], footnotes)


@register("writer.single_link")
def single_link(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: the document has exactly one link: the text ``link_text`` of the paragraph
    ``link_paragraph``, pointing to ``link_url``.

    Parameters: the document, ``link_text``, ``link_url``, ``link_paragraph``, ``name``.
    """
    document = task_document(state, params)
    if document is None:
        return
    found = links(document)
    yield check(params["name"],
                len(found) == 1 and found[0]["text"] == params["link_text"]
                and found[0]["url"] == params["link_url"] and found[0]["para"] == params["link_paragraph"],
                found)


@register("writer.tracked_changes")
def tracked_changes(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: no pending tracked change contains one of ``resolved_texts``, and one contains
    ``pending_text``.

    Parameters: the document, ``resolved_texts``, ``pending_text``, ``name``.
    """
    document = task_document(state, params)
    if document is None:
        return
    changes = document.get("redlines") or []
    unresolved = any(any(text in change.get("text", "") for text in params["resolved_texts"])
                     for change in changes)
    pending = any(params["pending_text"] in change.get("text", "") for change in changes)
    yield check(params["name"], not unresolved and pending, changes)


@register("writer.single_comment")
def single_comment(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: the document has exactly one comment; it reads ``comment_text`` (text tier) and is
    anchored on ``anchor_sentence``, with or without the sentence's last character (its full stop).

    Parameters: the document, ``comment_text``, ``anchor_sentence``, ``name``.
    """
    document = task_document(state, params)
    if document is None:
        return
    comments = document.get("comments") or []
    sentence = params["anchor_sentence"]
    yield check(params["name"],
                len(comments) == 1
                and text_equal(params["comment_text"], comments[0].get("content", "").strip(), rules=MACOS_RULES)
                and comments[0].get("anchor_text", "").strip() in (sentence, sentence[:-1]),
                comments)
