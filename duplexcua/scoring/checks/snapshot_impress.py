"""Checks on presentations collected as snapshots.

A presentation snapshot is ``{"kind", "slides", "shows"}``: ``slides`` lists ``{"name", "notes", ...}`` in
order, ``notes`` being the paragraphs of the speaker notes; ``shows`` maps the name of a custom slide show to
the names of its slides in order.

Every function audits the saved documents as ``snapshot_documents`` describes and adds the
``source_preservation:<path>`` checks.
"""
from __future__ import annotations

import copy
from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal, text_equal
from .guest_files import local_path
from .registry import Check, check, register
from .sections import collected, initial_state
from .snapshot_documents import (DOCUMENT, SOURCE_PREFIX, Finding, document_checks, finding,
                                 preserved)

_LINE_BREAKS = "\r\n"
_NO_NOTE = object()


def _note_for(notes: Mapping[str, str], slide_name: Any) -> Any:
    """The note text declared for a slide name, or ``_NO_NOTE``."""
    return next((text for name, text in notes.items() if slide_name == name), _NO_NOTE)


def _notes_audit(saved: Any, original: Any, data: Mapping[str, Any],
                 params: Mapping[str, Any]) -> Iterator[Finding]:
    notes = params["slide_notes"]
    expected = copy.deepcopy(original)
    for slide in expected["slides"]:
        wanted = _note_for(notes, slide["name"])
        if wanted is not _NO_NOTE:
            slide["notes"] = [wanted]
    written = copy.deepcopy(saved)
    for slide in written["slides"]:
        wanted = _note_for(notes, slide["name"])
        if wanted is not _NO_NOTE:
            slide["notes"] = [paragraph.rstrip(_LINE_BREAKS) for paragraph in slide["notes"]]
            if len(slide["notes"]) == 1 and text_equal(wanted, slide["notes"][0], rules=MACOS_RULES):
                slide["notes"] = [wanted]
    yield finding("notes_and_all_slide_content", written == expected)


def _same_but_notes(saved: Any, original: Any, params: Mapping[str, Any]) -> bool:
    """Whether two snapshots agree in everything but the notes of ``notes_slides``."""
    after, before = copy.deepcopy(saved), copy.deepcopy(original)
    for snapshot in (after, before):
        for slide in snapshot["slides"]:
            if any(slide["name"] == name for name in params["notes_slides"]):
                slide["notes"] = []
    return after == before


def _only_notes_changed(document: Mapping[str, Any], original: Any, params: Mapping[str, Any]) -> bool:
    """Whether a changed document differs from the original in the notes of ``notes_slides`` only, and is
    saved as shown."""
    return _same_but_notes(document["disk"], original, params) and document["live"] == document["disk"]


@register("snapshot_impress.notes_written")
def notes_written(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Speaker notes were written on some slides.

    ``notes_and_all_slide_content``   every slide named in ``slide_notes`` (``{slide name: text}``) has that
                                      text as its only notes paragraph (equal as text, final line breaks
                                      aside) and the presentation is otherwise as before

    The task's own document counts as preserved when only the notes of the slides in ``notes_slides``
    changed. Parameters: ``section``, ``document``, ``slide_notes``, ``notes_slides``.
    """
    yield from document_checks(state, params, _notes_audit, source_rule=_only_notes_changed)


@register("snapshot_impress.notes_written_somewhere")
def notes_written_somewhere(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """As ``snapshot_impress.notes_written``, with every requirement on one document in a single check.

    ``notes_and_all_slide_content``     some open document is saved as shown, holds the notes and is otherwise
                                        as before, and has the slide ``required_slide``
    ``source_preservation:<document>``  the task's document is open and differs from the initial one at most
                                        in the notes of the slides in ``notes_slides``

    Both fail when the document was not open before the trial. Parameters: ``section``, ``document``,
    ``slide_notes``, ``notes_slides``, ``required_slide``.
    """
    documents = collected(state, params).data.get("documents", [])
    before = collected(initial_state(state), params).data.get("documents", [])

    def of_task(rows: Any) -> Any:
        return next((row for row in rows if local_path(row["url"]) == params[DOCUMENT]), None) or {}

    original = of_task(before).get("disk")
    written = [_fully_written(document, original, params) for document in documents
               if not document.get("source_only") and document.get("disk") and original
               and document["disk"].get("kind") == original.get("kind")]
    current = of_task(documents)
    kept = (bool(original and current.get("disk")) and _same_but_notes(current["disk"], original, params)
            and current.get("live") == current["disk"])
    return [check("notes_and_all_slide_content", any(written)), check(SOURCE_PREFIX + params[DOCUMENT], kept)]


def _fully_written(document: Mapping[str, Any], original: Any, params: Mapping[str, Any]) -> bool:
    saved = document["disk"]
    return (all(found.ok for found in _notes_audit(saved, original, {}, params))
            and any(slide["name"] == params["required_slide"] for slide in saved["slides"])
            and document.get("live") == saved and not document.get("modified"))


def _show_audit(saved: Any, original: Any, data: Mapping[str, Any],
                params: Mapping[str, Any]) -> Iterator[Finding]:
    name = params["show_name"]
    shows = copy.deepcopy(saved["shows"])
    new = [show for show in shows if show not in original["shows"]]
    if len(new) == 1 and name_equal(name, new[0], rules=MACOS_RULES):
        shows[name] = shows.pop(new[0])
    yield finding("custom_show", shows == dict(original["shows"], **{name: params["show_slides"]}))
    yield preserved("slides_order_visibility_preserved", saved["slides"] == original["slides"])


@register("snapshot_impress.custom_show")
def custom_show(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A custom slide show was defined.

    ``custom_show``                         the shows are the initial ones plus one named ``show_name``
                                            (equal as a name) with exactly ``show_slides`` in order
    ``slides_order_visibility_preserved``   the slides themselves are as before

    Parameters: ``section``, ``document``, ``show_name``, ``show_slides``.
    """
    yield from document_checks(state, params, _show_audit)
