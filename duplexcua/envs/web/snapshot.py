"""The text of browser-tool results: sections, the page snapshot and the caps applied before the model sees it.

A playwright-mcp result is Markdown with ``### `` sections (``### Error``, ``### Result``, ``### Page``,
``### Snapshot``, ...). The snapshot is the accessibility tree of the page; it arrives inline or as a link to a
file the server wrote. Before a result reaches the model the link is expanded, the part before the snapshot is
cut at ``RESULT_CHARS`` and the snapshot at the interface's limit, with a marker that says how much was cut.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SNAPSHOT_HEADER = "### Snapshot"
PAGE_HEADER = "### Page"
ERROR_HEADER = "### Error"
CODE_HEADER = "### Ran Playwright code"
MODAL_STATE = "### Modal state"  # a dialog is open: the page cannot be captured until it is handled
RESULT_CHARS = 4000  # cap on the part of a result before its snapshot (search matches, errors)

SNAPSHOT_LINK = re.compile(r"-? ?\[Snapshot\]\(([^)]+)\)")
SNAPSHOT_NOT_SHOWN = "(snapshot not shown for this call)"
SNAPSHOT_UNAVAILABLE = "(snapshot unavailable)"
TRUNCATION_MARKER = re.compile(r"\n\[snapshot truncated: showing first (\d+) of (\d+) chars\]\s*\Z")
CLICK_CODE = re.compile(r"\nawait page\.(.+?)\.click\([^\n]*\);")
# The marker wherever it is visible, also inside JSON-escaped text.
VISIBLE_MARKER = re.compile(r"(?:\n|\\n)\[snapshot truncated: showing first (\d+) of (\d+) chars\]")


def parse_arguments(raw: Any) -> dict:
    """The arguments of a tool call as a dict. ``raw`` is JSON text (empty means no arguments) or an already
    decoded value. Raises ``ValueError`` when it is not JSON or not a JSON object."""
    args = json.loads(raw or "{}") if isinstance(raw, str) else raw
    if not isinstance(args, dict):
        raise ValueError("arguments must be a JSON object")
    return args


def is_error_text(text: str) -> bool:
    """Whether a result reports an error."""
    return ERROR_HEADER in text


def has_snapshot(text: str) -> bool:
    """Whether a result carries a page snapshot."""
    return SNAPSHOT_HEADER in text


def clicked_locator(text: str) -> str | None:
    """How the tool server addressed the element it clicked, from the code it reports having run: for
    ``await page.getByRole('button', { name: 'Save' }).click();`` the part between ``page.`` and ``.click``. None
    when the result of the click does not start with that code."""
    if not text.startswith(CODE_HEADER):
        return None
    match = CLICK_CODE.search(text.partition(PAGE_HEADER)[0])
    return match[1] if match else None


def cap_result(text: str, limit: int = RESULT_CHARS) -> str:
    """``text`` with the part before its snapshot cut at ``limit`` characters."""
    head, sep, snapshot = text.partition(SNAPSHOT_HEADER)
    if len(head) > limit:
        head = head[:limit] + f"\n... [result truncated at {limit} chars]\n"
    return head + sep + snapshot


def inline_snapshot(text: str, cwd: str | Path, with_snapshot: bool, limit: int) -> str:
    """``text`` with its snapshot link replaced by the linked file (read relative to ``cwd``) and the snapshot
    cut at ``limit`` characters.

    The count covers everything after the snapshot header. The first ``limit`` characters are kept exactly and
    a marker with both lengths is appended. A text that already ends in the marker for this ``limit`` is
    returned unchanged. With ``with_snapshot`` false the link is replaced by a placeholder instead.
    """
    def expand(match: re.Match) -> str:
        if not with_snapshot:
            return SNAPSHOT_NOT_SHOWN
        try:
            return (Path(cwd) / match[1]).resolve().read_text()
        except OSError:
            return SNAPSHOT_UNAVAILABLE

    text = SNAPSHOT_LINK.sub(expand, text)
    head, sep, body = text.partition(SNAPSHOT_HEADER)
    if sep and len(body) > limit:
        marker = TRUNCATION_MARKER.search(body)
        if marker and marker.start() == limit and int(marker[1]) == limit and int(marker[2]) > limit:
            return text
        text = head + sep + body[:limit] + f"\n[snapshot truncated: showing first {limit} of {len(body)} chars]"
    return text


def observation_fields(text: str) -> dict[str, Any]:
    """``{"truncated": True, "full_chars": n}`` when ``text`` shows a truncation marker, else ``{}``. Only the
    marker the model can see is read; the cut part of the page is never looked up."""
    matches = list(VISIBLE_MARKER.finditer(text))
    match = matches[-1] if matches else None
    if match and int(match[2]) > int(match[1]):
        return {"truncated": True, "full_chars": int(match[2])}
    return {}


def page_state(text: str) -> str | None:
    """The part of a result that describes the page: from ``### Page`` when that section precedes the snapshot,
    else from the snapshot header. None when the result carries no snapshot. What precedes it echoes the call
    (for example the text typed) and is not something seen on the page."""
    if not has_snapshot(text):
        return None
    snapshot_at = text.find(SNAPSHOT_HEADER)
    page_at = text.find(PAGE_HEADER)
    return text[page_at if 0 <= page_at < snapshot_at else snapshot_at:]
