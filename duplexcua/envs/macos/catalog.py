"""The no-command accessibility catalog, shared with the guest at image build time."""

import math

TOOLS = [
    {
        "name": "observe",
        "description": "Read only the foreground target window plus application menu bar, with bounds (position "
        "and size), screen metadata and visibility uncertainty, without images. Coordinates use "
        "the same bounded pixel grid as hybrid; derive points from bounds, never a screenshot. "
        "Missing geometry is explicit. First activate_app or pass expected_bundle_id. Wrong app "
        "is explicit. Electron enable/wait timeout is explicit and body_ready is only a "
        "heuristic. Find an element ID before acting. Use observation_id + next_cursor for more "
        "pages, or observation_id + root_id for a subtree (new lease). Increase max_depth for "
        "deferred subtrees. Pages are live, not an atomic snapshot. Read long values with "
        "read_element_text. Any action consumes IDs; read-only pages renew the lease. AX4 v2 "
        "default is a self-contained core PAGE between # AX4 BEGIN {JSON header} and # AX4 END. "
        'Nodes: two spaces per depth, - [id] AXRole "title" ("different description") = value '
        "[box=x,y,width,height states/actions]. Strings use JSON escaping; coordinates are exact "
        "screen-grid numbers; box=null means unavailable. AXUnknown with role=null means the "
        "captured role is null, distinct from literal AXUnknown. No nodes are filtered by "
        "default. Enabled defaults true, focused/selected/editable false, actions []; explicit "
        "null means unknown. Other fields are not inferred: "
        "read_element_text(observation_id,element_id,details=true) returns the FULL captured row, "
        "including writable_attributes, selection/range, geometry evidence and read errors, "
        "without reading text or consuming IDs. Captured null roles are readable with "
        "details=true; live identity, lease, app/window and screen checks still apply. The header "
        "contains meta plus standard keys from the immutable dictionary below, current "
        "observation_id/cursor, and a core focus line (full focused_element is included in that "
        "element details). Full means the complete current page; continue next_cursor, or "
        "observation_id+root_id for depth-limited subtrees. Filters are optional F1 Group/Layout "
        "containers with no name/value and actions=[] (writable attributes do not prevent "
        "folding), F2 F1 plus unnamed scroll areas, F3 known window intersections excluding "
        "hidden/unknown geometry, F4 only text or actions/writable/editable. F3 drops unknown "
        "geometry/window bounds; intersection is not proof of occlusion. Filters do not change "
        "traversal/cursors. A continuation prints original depth even if ancestors are on earlier "
        "pages; IDs remain actionable from this page alone. Optional response_mode=delta with "
        "base_ref requires retaining the EXACT previous full TEXT including header and markers. "
        "Delta JSON codec=text-lines patches previous.split(newline): [set,path,value] replaces, "
        "[del,path] deletes; paths are zero-based array positions, empty path replaces the whole "
        "array. Join with newline. No default-selection heuristic is needed. "
        "Missing/wrong/evicted baseline or larger delta returns full text. Omit delta parameters "
        "anytime to get full. ref identifies content, never authorizes element IDs or renews "
        "leases. Observation errors clear the delta baseline. Frameworks may fold only complete "
        "full snapshot marker blocks (also inside action results); never action "
        "outcomes/errors/details. Resolve deltas before folding; never use folded IDs. Codex CLI "
        "cannot be externally folded. Immutable standard metadata dictionary (inherit ONLY named "
        'keys): {"consistency":"live pages, not an atomic snapshot; app/window/identity/count '
        'changes invalidate references","coordinate_note":"No screenshot is captured or returned. '
        "screen uses the same bounded pixel grid as hybrid: origin top-left of main display, +x "
        "right, +y down. Derive coordinates from bounds; center=(x+width/2,y+height/2). Native "
        "AX/Quartz points are converted using display_bounds_points and points_per_pixel_x/y. "
        "Only main-display coordinates are actionable. Bounds are live AX reports, not proof of "
        "visibility or hit testing. Re-observe after every "
        'action.","profile_capabilities":{"coordinate_actions":true,"geometry":true,"screenshots":false},"scope":"focused '
        "foreground window (main-window fallback) plus its application menu "
        'bar","selection_scope":"selected flags in this page plus each container selection; use '
        'read_selection for remaining selected IDs","visibility_note":"AXHidden is app-reported; '
        "overlap, ancestor clipping and actual visibility are not determined. Outside means "
        'outside main display, possibly on another display."}',
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_nodes": {"type": "integer", "minimum": 1, "maximum": 500},
                "max_depth": {"type": "integer", "minimum": 0, "maximum": 50},
                "expected_bundle_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "root_id": {"type": "integer", "minimum": 1},
                "cursor": {"type": "string", "minLength": 1, "maxLength": 16384},
                "filters": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["F1", "F2", "F3", "F4"]},
                    "maxItems": 4,
                },
                "response_mode": {"type": "string", "enum": ["full", "delta"]},
                "base_ref": {"type": "string", "minLength": 1, "maxLength": 128},
                "wait_s": {"type": "number", "minimum": 0, "maximum": 5},
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "element_action",
        "description": "Use fresh observation_id + element_id and advertised actions/writable_attributes. "
        "press=AXPress; show_menu (also expand)=AXShowMenu, opening the element context menu only "
        "where supported; scroll_to=AXScrollToVisible, not page scrolling. focus/set_value "
        "require writable attributes; select replaces a writable container selection, else sets "
        "writable AXSelected (other selections may remain, reported explicitly); use select_many "
        "for an exact set. No coordinate fallback. Unsupported operations fail explicitly. "
        "Re-observe after every attempt.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "element_id": {"type": "integer", "minimum": 1},
                "action": {
                    "type": "string",
                    "enum": ["press", "set_value", "focus", "select", "expand", "show_menu", "scroll_to"],
                },
                "value": {"type": "string", "maxLength": 16384},
            },
            "required": ["observation_id", "element_id", "action"],
            "additionalProperties": False,
        },
    },
    {
        "name": "scroll_element",
        "description": "Scroll the specified container, direction and integer number of native pages (amount "
        "1–10). Requires advertised AXScroll*ByPage plus AXVisibleChildren/Rows readback. Returns "
        "visible content before/after; no observed change is an explicit failure, possibly a "
        "boundary. No wheel coordinates or guessed keyboard focus. Re-observe afterwards.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "element_id": {"type": "integer", "minimum": 1},
                "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
                "amount": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": ["observation_id", "element_id", "direction"],
            "additionalProperties": False,
        },
    },
    {
        "name": "select_many",
        "description": "Replace, add to, or remove from the selected element set. All IDs must have one common "
        "ancestor with writable AXSelectedRows/Children. Nonempty unique IDs required; remove the "
        "last item to clear. Returns actual selection, with explicit pagination notice above 100 "
        "items. No click emulation; unsupported or differing readback is failure. Re-observe "
        "afterwards.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "element_ids": {"type": "array", "items": {"type": "integer", "minimum": 1}, "maxItems": 100},
                "mode": {"type": "string", "enum": ["replace", "add", "remove"]},
            },
            "required": ["observation_id", "element_ids", "mode"],
            "additionalProperties": False,
        },
    },
    {
        "name": "select_text_range",
        "description": "Select text within ONE accessible text element by zero-based UTF-16 start and exclusive "
        "end, or exact text plus optional zero-based occurrence. Repeated matches require "
        "occurrence. Does not select across elements, PDF pixels, or text-marker-only editors. "
        "Requires readable text and writable AXSelectedTextRange, and verifies readback. A "
        "selected row is not a text selection. Re-observe afterwards; use read_element_text to "
        "read longer values.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "element_id": {"type": "integer", "minimum": 1},
                "start": {"type": "integer", "minimum": 0},
                "end": {"type": "integer", "minimum": 0},
                "text": {"type": "string", "minLength": 1, "maxLength": 16384},
                "occurrence": {"type": "integer", "minimum": 0},
            },
            "required": ["observation_id", "element_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_element_text",
        "description": "Read a bounded slice of one element current text without changing focus or consuming "
        "IDs. start/length use UTF-16 code units, next_start continues. details=true instead "
        "returns the complete captured element row (and full focused_element when matching), "
        "including non-text fields; start/length cannot be combined with details. Supports "
        "textual AXValue or AXStringForRange with AXNumberOfCharacters, never secure fields. No "
        "file or clipboard access. Avoid splitting surrogate pairs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "element_id": {"type": "integer", "minimum": 1},
                "details": {"type": "boolean"},
                "start": {"type": "integer", "minimum": 0},
                "length": {"type": "integer", "minimum": 1, "maximum": 4000},
            },
            "required": ["observation_id", "element_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_selection",
        "description": "Read selected members of a container using AXSelectedRows or AXSelectedChildren, with "
        "offset/limit and next_offset. Returns IDs usable in the same observation lease. "
        "Unsupported collection is explicit. Selection is live and can change between pages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "element_id": {"type": "integer", "minimum": 1},
                "attribute": {"type": "string", "enum": ["AXSelectedRows", "AXSelectedChildren"]},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "required": ["observation_id", "element_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "drag_drop",
        "description": "Drag from source element center to target center (inside), or 1 pixel inside its "
        "leading/trailing edge (before/after, capped at quarter extent). axis defaults to "
        "vertical; horizontal uses left/right edges. Uses fresh element geometry and the hybrid "
        "mouse backend, not a semantic placement guarantee. Returns actual pixel and native "
        "coordinates; missing/empty geometry, hidden elements or off-screen endpoints fail "
        "explicitly. No screenshots: derive coordinates from bounds. Re-observe to verify actual "
        "placement after every attempt.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "observation_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "source_id": {"type": "integer", "minimum": 1},
                "target_id": {"type": "integer", "minimum": 1},
                "placement": {"type": "string", "enum": ["before", "after", "inside"]},
                "axis": {"type": "string", "enum": ["vertical", "horizontal"]},
                "duration_s": {"type": "number", "minimum": 0.05, "maximum": 5},
            },
            "required": ["observation_id", "source_id", "target_id", "placement"],
            "additionalProperties": False,
        },
    },
    {
        "name": "click",
        "description": "Left click at the observe screen pixel grid. No screenshot is available. Derive "
        "coordinates from element bounds and screen metadata. Re-observe after every attempt to "
        "confirm results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "x": {"type": "number", "minimum": 0},
                "y": {"type": "number", "minimum": 0},
            },
            "required": ["screen_id", "x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "double_click",
        "description": "Double left click at the observe screen pixel grid. No screenshot is available. Derive "
        "coordinates from element bounds and screen metadata. Re-observe after every attempt to "
        "confirm results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "x": {"type": "number", "minimum": 0},
                "y": {"type": "number", "minimum": 0},
            },
            "required": ["screen_id", "x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "right_click",
        "description": "Right click at the observe screen pixel grid. No screenshot is available. Derive "
        "coordinates from element bounds and screen metadata. Re-observe after every attempt to "
        "confirm results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "x": {"type": "number", "minimum": 0},
                "y": {"type": "number", "minimum": 0},
            },
            "required": ["screen_id", "x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "move_pointer",
        "description": "Move pointer to the observe screen pixel grid. No screenshot is available. Derive "
        "coordinates from element bounds and screen metadata. Re-observe after every attempt to "
        "confirm results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "x": {"type": "number", "minimum": 0},
                "y": {"type": "number", "minimum": 0},
            },
            "required": ["screen_id", "x", "y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "drag",
        "description": "Left drag between the observe screen pixel grid; duration in seconds. No screenshot is "
        "available. Derive coordinates from element bounds and screen metadata. Re-observe after "
        "every attempt to confirm results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "x": {"type": "number", "minimum": 0},
                "y": {"type": "number", "minimum": 0},
                "to_x": {"type": "number", "minimum": 0},
                "to_y": {"type": "number", "minimum": 0},
                "duration_s": {"type": "number", "minimum": 0.05, "maximum": 5},
            },
            "required": ["screen_id", "x", "y", "to_x", "to_y"],
            "additionalProperties": False,
        },
    },
    {
        "name": "scroll",
        "description": "Scroll at the observe screen pixel grid. dx/dy are wheel lines; positive means left/up, "
        "negative right/down. No screenshot is available. Derive coordinates from element bounds "
        "and screen metadata. Re-observe after every attempt to confirm results.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "screen_id": {"type": "string", "minLength": 1, "maxLength": 16384},
                "x": {"type": "number", "minimum": 0},
                "y": {"type": "number", "minimum": 0},
                "dx": {"type": "integer", "minimum": -100, "maximum": 100},
                "dy": {"type": "integer", "minimum": -100, "maximum": 100},
            },
            "required": ["screen_id", "x", "y", "dy"],
            "additionalProperties": False,
        },
    },
    {
        "name": "type_text",
        "description": "Type Unicode into the current focused control, including Tab/newline key events. Observe "
        "focused_element and selected_text_range first; this cannot target an element ID or "
        "verify insertion. No coordinates. Re-observe afterwards.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 16384}},
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    {
        "name": "press_key",
        "description": "Send a named key plus optional cmd/ctrl/alt/shift to the foreground app. Use observe to "
        "check focus/selection before and after; shortcuts depend on the application. No "
        "coordinates, command execution, or automatic focus selection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "minLength": 1, "maxLength": 32},
                "modifiers": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["cmd", "ctrl", "alt", "shift"]},
                    "maxItems": 4,
                },
            },
            "required": ["key"],
            "additionalProperties": False,
        },
    },
    {
        "name": "activate_app",
        "description": "Activate/launch a checked bundle ID and set the expected application for later "
        "observations. Terminal apps are denied. A failed activation is explicit; observe reports "
        "target mismatch. This does not choose a document or a control.",
        "inputSchema": {
            "type": "object",
            "properties": {"bundle_id": {"type": "string", "minLength": 1, "maxLength": 16384}},
            "required": ["bundle_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "open_file",
        "description": "Open an existing absolute guest document path with its checked default app and set that "
        "app as expected. Not file-content reading, URLs, scripts, or application launch files. "
        "If focus has not switched yet, observe reports mismatch.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 16384}},
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "say",
        "description": "Speak the answer to the user; all spoken text is used for oral-answer evaluation. Does "
        "not inspect or change the interface.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "minLength": 1, "maxLength": 16384}},
            "required": ["text"],
            "additionalProperties": False,
        },
    },
]

BY_NAME = {t["name"]: t for t in TOOLS}
READ_ONLY = frozenset(("observe", "say", "read_element_text", "read_selection"))
POINTER_NAMES = {"click", "drag", "right_click", "move_pointer", "double_click", "scroll"}


def validate(name, args):
    definitions = BY_NAME
    if name not in definitions:
        raise ValueError("Unknown tool: " + name)
    schema = definitions[name]["inputSchema"]
    if not isinstance(args, dict) or set(args) - set(schema["properties"]):
        raise ValueError("Unknown arguments")
    if set(schema["required"]) - set(args):
        raise ValueError("Missing required arguments")

    def check(v, s):
        kind = s["type"]
        good = {
            "string": isinstance(v, str),
            "integer": type(v) is int,
            "number": type(v) in (int, float) and math.isfinite(v),
            "array": isinstance(v, list),
            "boolean": type(v) is bool,
        }[kind]
        if not good:
            raise ValueError("Invalid argument type")
        if "enum" in s and v not in s["enum"]:
            raise ValueError("Value outside enum")
        if kind in ("integer", "number") and not s.get("minimum", -math.inf) <= v <= s.get(
            "maximum", math.inf
        ):
            raise ValueError("Value outside range")
        if kind == "string" and not s.get("minLength", 0) <= len(v) <= s.get("maxLength", math.inf):
            raise ValueError("String outside length limit")
        if kind == "array":
            if len(v) > s.get("maxItems", math.inf):
                raise ValueError("Too many items")
            for item in v:
                check(item, s["items"])

    for key, value in args.items():
        check(value, schema["properties"][key])
    if name == "element_action" and (("value" in args) != (args["action"] == "set_value")):
        raise ValueError("value is required only for set_value")

    if name == "read_element_text" and args.get("details") and any(k in args for k in ("start", "length")):
        raise ValueError("details cannot be combined with start/length")
    if name == "observe":
        if len(args.get("filters", [])) != len(set(args.get("filters", []))):
            raise ValueError("filters must be unique")
        if "base_ref" in args and args.get("response_mode", "full") != "delta":
            raise ValueError("base_ref requires response_mode=delta")
        if args.get("response_mode") == "delta" and "base_ref" not in args:
            raise ValueError("delta requires base_ref; request full if baseline was lost")
        continuation = "cursor" in args or "root_id" in args
        if continuation != ("observation_id" in args) or ("cursor" in args and "root_id" in args):
            raise ValueError("Use observation_id with exactly one of cursor or root_id")
    if name == "select_many" and (
        not args["element_ids"] or len(set(args["element_ids"])) != len(args["element_ids"])
    ):
        raise ValueError("element_ids must be nonempty and unique")
    if name == "select_text_range":
        if "text" in args:
            if "start" in args or "end" in args:
                raise ValueError("Use exact text OR start/end")
        elif "start" not in args or "end" not in args or "occurrence" in args or args["end"] < args["start"]:
            raise ValueError("Require start <= end, or text with optional occurrence")
