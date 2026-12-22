"""Which interface elements an operation addressed, resolved from the observations the agent had.

An operation names its target by element id or by screen coordinates. Both refer to the
agent's latest ``observe`` result; the stored observation document of that call holds the
accessibility element tree. An element is resolved only when that observation was still
valid for the operation: it had returned, its lease had not run out, no state-changing call
ran in between, and the operation refers to the same observation and screen. The geometry is
that of the recorded boxes; occlusion and the actual effect of a click are not examined.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ..evidence.macos import Operation
from ..trial import Observations

IDENTITY_FIELDS = ("role", "subrole", "title", "description", "identifier", "value")
POINT_TOOLS = frozenset({"click", "double_click", "right_click", "drag", "move_pointer", "scroll"})
READ_ONLY_TOOLS = frozenset({"observe", "screenshot", "read_element_text", "read_selection", "say", "finish_task"})
DEFAULT_LEASE_S = 15
# The title of the nearest enclosing container of these roles becomes a field of the element's identity.
CONTAINER_TITLE_FIELDS = {"AXWindow": "window_title", "AXMenu": "menu_title", "AXMenuBar": "menu_title",
                          "AXMenuBarItem": "menu_title", "AXMenuItem": "menu_title"}
# An unnamed checkbox takes the name of an enclosing element of these roles when it is its only checkbox.
CHECKBOX_NAMING_ROLES = ("AXButton", "AXCell", "AXRow")
UNRESOLVED: list[Mapping[str, Any] | None] = [None]

Elements = Mapping[Any, Mapping[str, Any]]


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def element_page(document: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The element tree of a stored observation, or None when the observation failed or has none."""
    if not isinstance(document, Mapping):
        return None
    result = document.get("guest_result", document)
    if not isinstance(result, Mapping) or result.get("ok") is False or result.get("error"):
        return None
    return result if isinstance(result.get("elements"), list) else None


def _descends_from(element_id: Any, ancestor_id: Any, elements: Elements) -> bool:
    parent, visited = elements[element_id].get("parent_id"), set()
    while parent in elements and parent not in visited:
        if parent == ancestor_id:
            return True
        visited.add(parent)
        parent = elements[parent].get("parent_id")
    return False


def identity(element: Mapping[str, Any], elements: Elements) -> dict[str, Any]:
    """The fields a spec can name for an element: its own, and the titles of its window and menu."""
    out = {key: element[key] for key in IDENTITY_FIELDS if element.get(key) is not None}
    parent = element.get("parent_id")
    seen = {element["id"]}
    titled: set[str] = set()
    naming_ancestor_seen = False
    while parent in elements and parent not in seen:
        seen.add(parent)
        ancestor = elements[parent]
        if (element.get("role") == "AXCheckBox" and not out.get("title") and not out.get("description")
                and not naming_ancestor_seen and ancestor.get("role") in CHECKBOX_NAMING_ROLES
                and (ancestor.get("title") or ancestor.get("description"))):
            naming_ancestor_seen = True
            checkboxes = sum(1 for other_id, other in elements.items()
                             if other.get("role") == "AXCheckBox" and _descends_from(other_id, parent, elements))
            if checkboxes == 1:
                for key in ("title", "description"):
                    if ancestor.get(key):
                        out[key] = ancestor[key]
        name = CONTAINER_TITLE_FIELDS.get(ancestor.get("role"))
        if name and name not in titled and (name == "window_title" or ancestor.get("title")):
            # Only the nearest container counts; when it has no title the field stays unknown.
            titled.add(name)
            if ancestor.get("title") is not None:
                out[name] = ancestor["title"]
        parent = ancestor.get("parent_id")
    return out


def _box(element: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    bounds = element.get("bounds")
    if not isinstance(bounds, dict) or not all(_number(bounds.get(key)) for key in ("x", "y", "width", "height")):
        return None
    if bounds["width"] <= 0 or bounds["height"] <= 0:
        return None
    return bounds["x"], bounds["y"], bounds["x"] + bounds["width"], bounds["y"] + bounds["height"]


def element_at(elements: Elements, x: Any, y: Any) -> dict[str, Any] | None:
    """Identity of the single innermost element whose box contains the point, or None."""
    if not _number(x) or not _number(y):
        return None
    boxes = {key: _box(element) for key, element in elements.items()}
    boxes = {key: box for key, box in boxes.items()
             if box is not None and box[0] <= x < box[2] and box[1] <= y < box[3]}

    def inside(child: Any, parent: Any) -> bool:
        a, b = boxes[child], boxes[parent]
        if not (b[0] <= a[0] and b[1] <= a[1] and a[2] <= b[2] and a[3] <= b[3]):
            return False
        return a != b or _descends_from(child, parent, elements)

    innermost = [key for key in boxes if not any(other != key and inside(other, key) for other in boxes)]
    return identity(elements[innermost[0]], elements) if len(innermost) == 1 else None


class ElementResolver:
    """Resolves the targets of the operations of one trial; ``operations`` must be in start order."""

    def __init__(self, operations: Sequence[Operation], observations: Observations):
        self.operations = operations
        self.observes = [operation for operation in operations if operation.tool == "observe"]
        self.pages = {id(operation): element_page(observations.document(operation.observation))
                      for operation in self.observes}

    def _elements(self, operation: Operation, prior: Sequence[Operation], observation_id: Any) -> Elements | None:
        """The element tree of one observation, joined over its continuation pages."""
        elements: dict[Any, Mapping[str, Any]] = {}
        for observe in reversed(prior):
            page = self.pages[id(observe)]
            if not page or page.get("observation_id") != observation_id:
                break
            if observe.end_t is None or observe.end_t > operation.t:
                return None
            page_ids = set()
            for element in page["elements"]:
                if not isinstance(element, dict) or type(element.get("id")) not in (str, int):
                    return None
                if element["id"] in page_ids:
                    return None
                page_ids.add(element["id"])
                elements.setdefault(element["id"], element)
        return elements

    def _stale(self, operation: Operation, latest: Operation) -> bool:
        return any(other is not operation and other.tool not in READ_ONLY_TOOLS and other.t < operation.t
                   and (other.end_t is None or other.end_t >= latest.t) for other in self.operations)

    def resolve(self, operation: Operation) -> list[Mapping[str, Any] | None]:
        """Identity of each element the operation addressed; ``[None]`` when its observation cannot be used."""
        arguments = operation.arguments
        prior = [observe for observe in self.observes if observe.t < operation.t]
        if not prior:
            return UNRESOLVED
        latest = prior[-1]
        page = self.pages[id(latest)]
        if latest.end_t is None or latest.end_t > operation.t or page is None or latest.error:
            return UNRESOLVED
        observation_id = page.get("observation_id")
        if not observation_id or ("observation_id" in arguments and arguments["observation_id"] != observation_id):
            return UNRESOLVED
        lease = page.get("lease_seconds", DEFAULT_LEASE_S)
        if not _number(lease) or lease <= 0 or operation.t - latest.t > lease:
            return UNRESOLVED
        if self._stale(operation, latest):
            return UNRESOLVED
        elements = self._elements(operation, prior, observation_id)
        if elements is None:
            return UNRESOLVED
        if operation.tool in POINT_TOOLS:
            screen = page.get("screen") or {}
            screen_id = screen.get("screen_id", page.get("screen_id"))
            if screen_id is not None and arguments.get("screen_id") != screen_id:
                return UNRESOLVED
            points = [(arguments.get("x"), arguments.get("y"))]
            if operation.tool == "drag":
                points.append((arguments.get("to_x"), arguments.get("to_y")))
            return [element_at(elements, x, y) for x, y in points]
        if operation.tool == "select_many":
            ids = arguments.get("element_ids")
        elif operation.tool == "drag_drop":
            ids = [arguments.get("source_id"), arguments.get("target_id")]
        else:
            ids = [arguments.get("element_id")]
        if not isinstance(ids, list) or not ids or "observation_id" not in arguments:
            return UNRESOLVED
        return [identity(elements[key], elements) if type(key) in (str, int) and key in elements else None
                for key in ids]


def resolve_elements(operations: Sequence[Operation], observations: Observations) -> None:
    """Fill ``elements`` of every operation; a malformed observation leaves the target unresolved."""
    resolver = ElementResolver(operations, observations)
    for operation in operations:
        try:
            operation.elements = list(resolver.resolve(operation))
        except (TypeError, ValueError, AttributeError):
            operation.elements = list(UNRESOLVED)
