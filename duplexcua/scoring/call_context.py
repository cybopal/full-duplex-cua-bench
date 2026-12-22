"""Further recorded evidence about a call, for the question which call first implemented a new request.

The judge is first shown every call with the observed label of its target. When that is not
enough (it answers ``review``, or a target was not in the observation) the same question is
asked again with more of what the trial recorded, one level at a time:

``context``   what the executor reported about the target, the label a stale reference had when it
              was last visible, or the labels of the rows and groups around the target;
``effects``   the application change only this call can have caused, or the texts inside an
              otherwise anonymous row or cell;
``focus``     the search terms and headings of the page a call led to, or the application and
              control that had the keyboard focus.

Every level includes the previous ones. All of it is observed evidence; nothing the agent
said about its own call is used, and the judge is told neither times nor results.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence
from urllib.parse import parse_qs, urlsplit

from ..api import Event
from .judge import REMOVED
from .response_review import CONTEXT, EFFECTS, FOCUS, TARGETED_TOOLS, UNKNOWN, WITHHELD, CaseBuilder
from .rules.adjustment import effect_causes

LABEL_CAP = 395
STALE_REF = re.compile(r"(?:f\d+)?e\d+")
LOCATOR = re.compile(r"getBy|locator\(|frameLocator\(")
EFFECT_KIND = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
EFFECT_FIELDS = ("title", "name", "text", "subject", "object", "body", "to", "from", "pinned", "lines", "value",
                 "status", "folder", "content", "label", "track", "artist", "items", "role", "amount", "quantity",
                 "visibility", "reply_to", "playlist", "position", "course", "post_title")
SEARCH_PARAMETERS = ("q", "search", "query", "searchterm", "search_query", "keyword")
HEADING = re.compile(r'heading ".+?" .*level=1\]')
UNREADABLE = (WITHHELD, REMOVED)
UNREADABLE_ATTRIBUTE = "NON_SCALAR_ATTRIBUTE"
TEXT_BODY_ROLES = ("AXTextArea", "AXSecureTextField", "AXWebArea")
ROW_ROLES = ("AXRow", "AXCell", "AXListItem", "AXOutlineRow")
CONTAINER_ROLES = ("AXRow", "AXCell", "AXGroup", "AXListItem")
TEXT_ROLES = ("AXStaticText", "AXHeading", "AXLink", "AXButton")
KEYBOARD_TOOLS = ("press_key", "type_text")


def _stops_description(entry: Sequence[Any]) -> bool:
    """Is this the first call whose meaning is unknown? Later calls are not shown to the judge anyway."""
    return (entry[2] == UNKNOWN and entry[1] in TARGETED_TOOLS) or WITHHELD in str(entry)


class WebContext:
    """Adds recorded evidence to the described calls of a browser trial."""

    def __init__(self, events: Sequence[Event], calls: Sequence[Mapping[str, Any]], builder: CaseBuilder):
        self.events, self.builder = events, builder
        self.calls = {c["index"]: c for c in calls}
        self.snapshots: dict[str, Any] = {}

    def add(self, described: list[list[Any]], level: str) -> bool:
        """Extend the labels in place up to ``level``; False when the level itself had nothing to add."""
        self._executor_reports(described)
        used = level == CONTEXT
        if level in (EFFECTS, FOCUS):
            used |= self._effects(described)
        if level == FOCUS:
            used |= self._pages(described)
        return used

    def _snapshot(self, name: Any) -> Any:
        if name not in self.snapshots:
            self.snapshots[name] = self.builder.snapshot(name)
        return self.snapshots[name]

    def _executor_reports(self, described: list[list[Any]]) -> None:
        for entry in described:
            index, tool, label, _ = entry
            if tool != "click":
                continue
            call = self.calls[index]
            if call["error"] is False:
                locator = call.get("locator")
                if (isinstance(locator, str) and LOCATOR.match(locator)
                        and not self.builder.sensitive.search(locator)):
                    entry[2] = ("executor locator: " + self.builder.clean(locator, 230)
                                + (" | " + label if label != UNKNOWN else ""))[:LABEL_CAP]
            elif call["error"] is True and label == UNKNOWN:
                entry[2] = self._stale_label((call.get("arguments") or {}).get("target"), index) or UNKNOWN

    def _stale_label(self, ref: Any, index: int) -> str:
        """Label a failed call's reference had in earlier observations; "" unless it was always the same."""
        if not ref or not STALE_REF.fullmatch(ref):
            return ""
        labels = set()
        for name in dict.fromkeys(e.get("file") for e in self.events[:index] if e["kind"] == "observation"):
            snapshot = self._snapshot(name)
            if snapshot is None or ref not in snapshot[1]:
                continue
            lines, lines_of, _ = snapshot
            if lines_of[ref] is None:
                return ""
            label = self.builder.content(lines[lines_of[ref]])
            if not label or label == WITHHELD:
                return ""
            labels.add(label)
        return "failed call, prior snapshot for same ref: " + labels.pop() if len(labels) == 1 else ""

    def _effect_text(self, effect: Event) -> str:
        kind = effect.get("change", "")
        if not EFFECT_KIND.fullmatch(kind):
            return ""
        parts = [kind]
        for name in EFFECT_FIELDS:
            value = effect.get(name)
            if value is None or isinstance(value, dict) or (
                    isinstance(value, list) and any(isinstance(x, (list, dict)) for x in value)):
                continue
            text = self.builder.clean(value, 68)
            if text and text not in UNREADABLE:
                parts.append(name + "=" + text)
        return " ".join(parts)[:185]

    def _effects(self, described: list[list[Any]]) -> bool:
        shown = {entry[0] for entry in described}
        cause = effect_causes(self.events, [c for i, c in self.calls.items() if i in shown])
        by_call: dict[int, list[str]] = {}
        for effect in self.events:
            if effect["kind"] != "state_change":
                continue
            after, calls = cause(effect)
            text = self._effect_text(effect) if after is True and len(calls) == 1 else ""
            if text:
                by_call.setdefault(calls[0], []).append(text)
        used = False
        for entry in described:
            if _stops_description(entry):
                break
            if entry[0] in by_call:
                entry[2] = (entry[2][:175] + " | only call in change window: "
                            + " / ".join(by_call[entry[0]]))[:LABEL_CAP]
                used = True
        return used

    def _next_observation(self, index: int) -> Any:
        for event in self.events[index + 1:]:
            if event["kind"] == "tool_call":
                return None
            if event["kind"] == "observation":
                return event.get("file")
        return None

    def heading(self, name: Any) -> str:
        """Title and first main heading of the page in an observation."""
        snapshot = self._snapshot(name) if name else None
        if snapshot is None:
            return ""
        lines = snapshot[0]
        title = next((s.partition("Page Title:")[2] for s in lines[:10] if "Page Title:" in s), "")
        heading = next((self.builder.content(s) for s in lines if HEADING.search(s)), "")
        text = self.builder.clean(title + " " + heading, 110)
        return text if text not in UNREADABLE else ""

    def next_heading(self, index: int) -> str:
        """Heading of the page shown right after a call, before any other call."""
        return self.heading(self._next_observation(index))

    def search_terms(self, url: Any) -> str:
        """The decoded search terms of a URL."""
        try:
            parsed = urlsplit(url)
        except (ValueError, TypeError, AttributeError):
            return ""
        for query in (parsed.query, parsed.fragment.partition("?")[2]):
            for name, values in parse_qs(query).items():
                if name.lower() in SEARCH_PARAMETERS and len(values) == 1:
                    text = self.builder.clean(values[0], 90)
                    if text not in UNREADABLE:
                        return text
        return ""

    def _pages(self, described: list[list[Any]]) -> bool:
        used = False
        for entry in described:
            index, tool, label, _ = entry
            if _stops_description(entry):
                break
            call = self.calls[index]
            added = []
            if tool == "navigate":
                terms = self.search_terms((call.get("arguments") or {}).get("url", ""))
                if terms:
                    added.append("search terms: " + terms)
            shown = self.next_heading(index)
            if shown and call["error"] is False and (
                    tool == "navigate" or shown != self.heading(call.get("observation"))):
                added.append("next page: " + shown)
            extra = " | ".join(added)
            if added and len(label) + len(extra) + 3 <= 400:   # never truncate the evidence already shown
                entry[2] = label + " | " + extra
                used = True
        return used


class DesktopContext:
    """Adds recorded evidence to the label of one desktop operation, from the accessibility snapshots.

    ``focus_label`` and ``add_focused_element`` belong to the ``focus`` level: a focused element
    can be missing from a paged element tree although the same snapshot reports it.
    """

    def __init__(self, frames: Sequence[Mapping[str, Any]], builder: CaseBuilder, level: str):
        self.builder, self.level = builder, level
        self.used = level == CONTEXT
        self.frames = [self._with_focused_element(f) for f in frames] if level == FOCUS else list(frames)
        self._previous_t: float | None = None

    def _with_focused_element(self, frame: Mapping[str, Any]) -> dict[str, Any]:
        focused = frame.get("focused_element") or {}
        label = self._focus_label(focused)
        elements, added = frame["elements"], None
        if type(focused.get("id")) is int and label and not any(e.get("id") == focused["id"] for e in elements):
            elements, added = [*elements, focused], focused["id"]
        return dict(frame, elements=elements, added_id=added, focus_label=label,
                    app_label=self.builder.clean(frame.get("app"), 40))

    def _focus_label(self, element: Mapping[str, Any]) -> str:
        if not element or element.get("role") == "AXSecureTextField":
            return ""
        parts = [element.get(k) for k in ("role", "title", "description", "value")]
        text = self.builder.clean(" ".join(p for p in parts if isinstance(p, str) and p != UNREADABLE_ATTRIBUTE), 100)
        return text if text not in UNREADABLE else ""

    def label(self, op: Mapping[str, Any], label: str) -> str:
        """The label of an operation with everything the level adds. Call it once per operation, in order."""
        label = self._surroundings(op, label)
        if self.level in (EFFECTS, FOCUS):
            label = self._contents(op, label)
        if self.level == FOCUS:
            label = self._focus(op, label)
        return label

    def _surroundings(self, op: Mapping[str, Any], label: str) -> str:
        args = op["arguments"]
        if label == UNKNOWN or not args.get("observation_id") or not args.get("element_id"):
            return label
        frame = next((f for f in reversed(self.frames) if f["t"] <= op["t"] and f["id"] == args["observation_id"]
                      and f["observation"] == op.get("observation")), None)
        if not frame:
            return label
        elements = {e["id"]: e for e in frame["elements"]}
        node = elements.get(args["element_id"])
        if not node or len(elements) != len(frame["elements"]):
            return label

        def text(element: Mapping[str, Any]) -> str:
            if element.get("role") in TEXT_BODY_ROLES:
                return ""
            words = self.builder.clean(" ".join(str(element.get(k) or "") for k in ("title", "description", "value")), 60)
            return words if words not in (*UNREADABLE, UNREADABLE_ATTRIBUTE) else ""

        hints: list[str] = []
        for _ in range(5):
            parent = elements.get(node.get("parent_id"))
            if not parent or parent.get("role") == "AXWindow":
                break
            if text(parent):
                hints.append("parent " + text(parent))
            if parent.get("role") in ROW_ROLES:
                for child in frame["elements"]:
                    if child.get("parent_id") == parent["id"] and child["id"] != node["id"] and text(child):
                        hints.append("same row " + text(child))
                    if len(hints) >= 3:
                        break
                break
            node = parent
        return (label + " | " + " / ".join(hints[:3]))[:LABEL_CAP] if hints else label

    def _contents(self, op: Mapping[str, Any], label: str) -> str:
        args = op["arguments"]
        if label == UNKNOWN or not op.get("observation") or not args.get("observation_id"):
            return label
        frame = next((f for f in self.frames if f["id"] == args["observation_id"] and f["t"] <= op["t"]
                      and f["observation"] == op["observation"]), None)
        if not frame:
            return label
        evidence = []
        for root in sorted({args[k] for k in ("element_id", "source_id", "target_id") if k in args}):
            node = next((e for e in frame["elements"] if e.get("id") == root), None)
            if not node or node.get("role") not in CONTAINER_ROLES:
                continue
            level, texts = {root}, []
            for _ in range(2):
                children = [e for e in frame["elements"] if e.get("parent_id") in level]
                level = {e["id"] for e in children}
                for element in children:
                    if element.get("role") not in TEXT_ROLES:
                        continue
                    text = self.builder.clean(
                        element.get("title") or element.get("value") or element.get("description"), 64)
                    if text and text not in (*UNREADABLE, UNREADABLE_ATTRIBUTE) and text not in label:
                        texts.append(text)
            if 0 < len(texts) <= 4:
                side = "source" if root == args.get("source_id") else "target"
                evidence.append(side + " contains " + " / ".join(texts))
        if not evidence:
            return label
        self.used = True
        return (label[:180] + " | " + " | ".join(evidence))[:LABEL_CAP]

    def _focus(self, op: Mapping[str, Any], label: str) -> str:
        args = op["arguments"]
        frame = next((f for f in reversed(self.frames) if f["t"] <= op["t"]
                      and (not args.get("observation_id") or args["observation_id"] == f["id"])), None)
        if not frame:
            return label
        if args.get("element_id") is not None and frame["added_id"] == args["element_id"] and label != UNKNOWN:
            self.used = True
        # The focus only explains keyboard input, and only while no other operation came in between.
        if op["name"] in KEYBOARD_TOOLS and (self._previous_t is None or frame["t"] > self._previous_t):
            seen = " ".join(x for x in (frame["app_label"], frame["focus_label"]) if x)
            if seen:
                label = "previous observation (app / focused control): " + seen
                self.used = True
        self._previous_t = op["t"]
        return label
