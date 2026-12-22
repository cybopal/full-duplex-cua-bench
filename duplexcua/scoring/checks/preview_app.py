"""Checks on the PDF viewer itself and on the clipboard.

``state["preview"]`` is ``{"running", "windows": [title, ...]}``; ``state["clipboard"]`` is the clipboard's
text.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .pdf_records import single_spaced
from .registry import Check, check, register

APPLICATION = "preview"
CLIPBOARD = "clipboard"
MAX_REPORTED_CHARACTERS = 200


@register("preview.running")
def running(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``preview_running``: the viewer is running and, when ``window_title`` is given, one of its windows has
    that text in its title."""
    application = state.get(APPLICATION) or {}
    titled = True
    if "window_title" in params:
        titled = any(params["window_title"] in str(window) for window in application.get("windows") or [])
    yield check("preview_running", bool(application.get("running")) and titled, application)


@register("preview.clipboard_text")
def clipboard_text(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``clipboard_exact_sentence``: the clipboard holds ``expected_sentence`` and nothing else, white space
    aside."""
    expected = params["expected_sentence"]
    actual = single_spaced(state.get(CLIPBOARD) or "")
    yield check("clipboard_exact_sentence", actual == expected,
                {"expected": expected, "actual": actual[:MAX_REPORTED_CHARACTERS]})
