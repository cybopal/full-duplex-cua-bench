"""Full accessibility snapshots and the projection sent to the voice model."""

from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import re

COORDINATE_NOTE = (
    "No screenshot is captured or returned. screen uses the same bounded pixel grid as hybrid: "
    "origin top-left of main display, +x right, +y down. Derive coordinates from bounds; "
    "center=(x+width/2,y+height/2). Native AX/Quartz points are converted using "
    "display_bounds_points and points_per_pixel_x/y. Only main-display coordinates are actionable. "
    "Bounds are live AX reports, not proof of visibility or hit testing. Re-observe after every action."
)

VISIBILITY_NOTE = (
    "AXHidden is app-reported; overlap, ancestor clipping and actual visibility are not determined. "
    "Outside means outside main display, possibly on another display."
)

STANDARD = {
    "coordinate_note": COORDINATE_NOTE,
    "visibility_note": VISIBILITY_NOTE,
    "scope": "focused foreground window (main-window fallback) plus its application menu bar",
    "selection_scope": "selected flags in this page plus each container selection; use read_selection for remaining selected IDs",
    "consistency": "live pages, not an atomic snapshot; app/window/identity/count changes invalidate references",
    "profile_capabilities": {"geometry": True, "coordinate_actions": True, "screenshots": False},
}


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=True)


def reference(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()[:24]


BEGIN = "# AX4 BEGIN "
END = "# AX4 END"
DEFAULTS = {
    "enabled": True,
    "focused": False,
    "selected": False,
    "editable": False,
    "expanded": None,
    "actions": [],
}
CORE = {"id", "parent_id", "depth", "role", "subrole", "title", "description", "value", "bounds", *DEFAULTS}


def line(row, depth=None):
    text = "  " * max(0, row.get("depth", 0) if depth is None else depth)
    text += "- [" + str(row["id"]) + "] " + str(row.get("role") or "AXUnknown")
    title, description = row.get("title"), row.get("description")
    if title not in (None, ""):
        text += " " + dump(title)
    if description not in (None, "") and description != title:
        text += (" (" + dump(description) + ")") if title not in (None, "") else " " + dump(description)
    if row.get("value") is not None:
        text += " = " + dump(row["value"])
    bounds = row.get("bounds")
    attrs = [
        "box=" + (",".join(dump(bounds[k]) for k in ("x", "y", "width", "height")) if bounds else "null")
    ]
    if row.get("role") is None:
        attrs.append("role=null")
    if row.get("subrole"):
        attrs.append("subrole=" + dump(row["subrole"]))
    for key, default in DEFAULTS.items():
        if key in row and dump(row[key]) != dump(default):
            attrs.append(key + "=" + dump(row[key]))
    # Safety-relevant exceptions must be visible before coordinate/text actions.
    for key in (
        "secure_text_redacted",
        "capabilities_unavailable",
        "title_truncated",
        "description_truncated",
        "value_truncated",
    ):
        if row.get(key):
            attrs.append(key + "=true")
    visibility = row.get("visibility") or {}
    if visibility.get("ax_hidden") is True:
        attrs.append("hidden=true")
    intersection = visibility.get("main_display_intersection")
    if intersection in ("outside", "partial", "empty"):
        attrs.append("display=" + dump(intersection))
    return text + " [" + " ".join(attrs) + "]"


def has_text(row):
    return any(row.get(k) not in (None, "") for k in ("title", "description", "value"))


def interactive(row):
    return bool(row.get("actions") or row.get("writable_attributes") or row.get("editable"))


def visible(row, window):
    # F3 retains only known window intersections; AX cannot prove occlusion.
    if (row.get("visibility") or {}).get("ax_hidden") is True:
        return False
    box = row.get("bounds")
    if not box or not window:
        return False
    return (
        box["width"] > 0
        and box["height"] > 0
        and box["x"] < window["x"] + window["width"]
        and box["x"] + box["width"] > window["x"]
        and box["y"] < window["y"] + window["height"]
        and box["y"] + box["height"] > window["y"]
    )


def filtered_rows(value, filters=(), context=None):
    enabled = set(filters)
    rows = value["elements"]
    allrows = dict(context or {})
    allrows.update({r["id"]: r for r in rows})
    window = value.get("window_bounds") or (allrows.get(value.get("window_root_id")) or {}).get("bounds")
    removed = set()
    for r in allrows.values():
        layout = (
            r.get("role") in ("AXGroup", "AXLayoutArea", "AXLayoutItem")
            and not has_text(r)
            and r.get("actions") == []
        )
        scroll = r.get("role") == "AXScrollArea" and not any(r.get(k) for k in ("title", "description"))
        if (
            ("F1" in enabled or "F2" in enabled)
            and layout
            or "F2" in enabled
            and scroll
            or "F3" in enabled
            and not visible(r, window)
            or "F4" in enabled
            and not (has_text(r) or interactive(r))
        ):
            removed.add(r["id"])
    out = []
    for r in rows:
        if r["id"] in removed:
            continue
        depth = r.get("depth", 0)
        parent = r.get("parent_id")
        visited = set()
        while parent in allrows and parent not in visited:
            visited.add(parent)
            if parent in removed:
                depth -= 1
            parent = allrows[parent].get("parent_id")
        out.append((r, max(0, depth)))
    return out


def _header(value, filters, shown, content_ref):
    meta = {k: deepcopy(v) for k, v in value.items() if k not in ("elements", "focused_element")}
    standard = [k for k, v in STANDARD.items() if k in meta and dump(meta[k]) == dump(v)]
    for key in standard:
        del meta[key]
    focus = value.get("focused_element")
    return {
        "ax4": 2,
        "mode": "full",
        "ref": content_ref,
        "meta": meta,
        "standard": standard,
        "focus_present": "focused_element" in value,
        "focus": line(focus, 0) if focus else None,
        "filters": sorted(filters),
        "shown": shown,
        "omitted_by_filter": len(value["elements"]) - shown,
    }


def snapshot(value, filters=(), context=None):
    rows = filtered_rows(value, filters, context)
    content_ref = reference(
        {"value": value, "filters": sorted(filters), "projection": [(r["id"], d) for r, d in rows]}
    )
    head = _header(value, filters, len(rows), content_ref)
    return BEGIN + dump(head) + "\n" + "\n".join(line(r, d) for r, d in rows) + "\n" + END


def snapshot_size(value, row_chars):
    """Exact unfiltered full-text size; row_chars=sum(len(line(row))+1).

    Content hashes have a fixed 24-character length. Metadata, escaping, focus,
    markers and all pending/error entries are counted on every candidate.
    """
    n = len(value["elements"])
    head = _header(value, (), n, "0" * 24)
    return len(BEGIN) + len(dump(head)) + 1 + row_chars + (0 if n else 1) + len(END)


_BOX = re.compile(r"box=(-?\d+(?:\.\d+)?(?:,-?\d+(?:\.\d+)?){3})")
_NULL_STATE = re.compile(r" (?:enabled|selected|editable|focused)=null(?= |\]|$)")


def slim_interface_result(result, *, enabled=True):
    """Only shorten AX4 node metadata in the copy sent to the model."""
    if not enabled:
        return result
    shortened = deepcopy(result)
    for block in shortened.get("content", []):
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        lines = block.get("text", "").splitlines(keepends=True)
        if not lines or not lines[0].startswith("# AX4 BEGIN "):
            continue
        for index, line in enumerate(lines):
            if not re.match(r"^\s*- \[\d+\] ", line):
                continue
            marker = line.rfind(" [box=")
            if marker < 0:
                continue
            prefix, metadata = line[:marker], line[marker:]
            metadata = _BOX.sub(
                lambda match: (
                    "box="
                    + ",".join(
                        str(int(Decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
                        for value in match.group(1).split(",")
                    )
                ),
                metadata,
                count=1,
            )
            action_start = metadata.find(" actions=")
            state_part, actions = (
                (metadata[:action_start], metadata[action_start:]) if action_start >= 0 else (metadata, "")
            )
            metadata = _NULL_STATE.sub("", state_part) + actions
            lines[index] = prefix + metadata
        block["text"] = "".join(lines)
    return shortened


class Renderer:
    """Preserve parent context across pages and subtree requests, never across independent observations."""

    def __init__(self, limit=40000):
        self.limit = limit
        self.context = {}
        self.observation_id = None

    def response(self, name, args, result):
        if name == "observe" and result.get("ok", True) and isinstance(result.get("elements"), list):
            if self.observation_id != result.get("observation_id"):
                if not (args.get("root_id") and args.get("observation_id") == self.observation_id):
                    self.context.clear()
                self.observation_id = result.get("observation_id")
            self.context.update({r["id"]: r for r in result["elements"]})
            text = snapshot(result, args.get("filters", ()), self.context)
        else:
            text = json.dumps(result, ensure_ascii=False)
        if len(text) > self.limit:
            raise ValueError(
                "AX_RESPONSE_LIMIT: result exceeds text_limit; reduce max_nodes/limit or raise --text-limit. Re-observe from root if a cursor was consumed."
            )
        return {"content": [{"type": "text", "text": text}], "isError": not result.get("ok", True)}
