"""Validation for the internal inspection client."""

import math

POINTER_NAMES = {"click", "double_click", "drag", "move_pointer", "right_click", "scroll"}
AX1_BY_NAME = {
    "activate_app": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {"bundle_id": {"maxLength": 16384, "minLength": 1, "type": "string"}},
            "required": ["bundle_id"],
            "type": "object",
        }
    },
    "click": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "screen_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "x": {"minimum": 0, "type": "number"},
                "y": {"minimum": 0, "type": "number"},
            },
            "required": ["screen_id", "x", "y"],
            "type": "object",
        }
    },
    "double_click": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "screen_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "x": {"minimum": 0, "type": "number"},
                "y": {"minimum": 0, "type": "number"},
            },
            "required": ["screen_id", "x", "y"],
            "type": "object",
        }
    },
    "drag": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "duration_s": {"maximum": 5, "minimum": 0.05, "type": "number"},
                "screen_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "to_x": {"minimum": 0, "type": "number"},
                "to_y": {"minimum": 0, "type": "number"},
                "x": {"minimum": 0, "type": "number"},
                "y": {"minimum": 0, "type": "number"},
            },
            "required": ["screen_id", "x", "y", "to_x", "to_y"],
            "type": "object",
        }
    },
    "drag_drop": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "axis": {"enum": ["vertical", "horizontal"], "type": "string"},
                "duration_s": {"maximum": 5, "minimum": 0.05, "type": "number"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "placement": {"enum": ["before", "after", "inside"], "type": "string"},
                "source_id": {"minimum": 1, "type": "integer"},
                "target_id": {"minimum": 1, "type": "integer"},
            },
            "required": ["observation_id", "source_id", "target_id", "placement"],
            "type": "object",
        }
    },
    "element_action": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "action": {
                    "enum": ["press", "set_value", "focus", "select", "expand", "show_menu", "scroll_to"],
                    "type": "string",
                },
                "element_id": {"minimum": 1, "type": "integer"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "value": {"maxLength": 16384, "type": "string"},
            },
            "required": ["observation_id", "element_id", "action"],
            "type": "object",
        }
    },
    "move_pointer": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "screen_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "x": {"minimum": 0, "type": "number"},
                "y": {"minimum": 0, "type": "number"},
            },
            "required": ["screen_id", "x", "y"],
            "type": "object",
        }
    },
    "observe": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "cursor": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "expected_bundle_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "max_depth": {"maximum": 50, "minimum": 0, "type": "integer"},
                "max_nodes": {"maximum": 500, "minimum": 1, "type": "integer"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "root_id": {"minimum": 1, "type": "integer"},
                "wait_s": {"maximum": 5, "minimum": 0, "type": "number"},
            },
            "required": [],
            "type": "object",
        }
    },
    "open_file": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {"path": {"maxLength": 16384, "minLength": 1, "type": "string"}},
            "required": ["path"],
            "type": "object",
        }
    },
    "press_key": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "key": {"maxLength": 32, "minLength": 1, "type": "string"},
                "modifiers": {
                    "items": {"enum": ["cmd", "ctrl", "alt", "shift"], "type": "string"},
                    "maxItems": 4,
                    "type": "array",
                },
            },
            "required": ["key"],
            "type": "object",
        }
    },
    "read_element_text": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "element_id": {"minimum": 1, "type": "integer"},
                "length": {"maximum": 4000, "minimum": 1, "type": "integer"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "start": {"minimum": 0, "type": "integer"},
            },
            "required": ["observation_id", "element_id"],
            "type": "object",
        }
    },
    "read_selection": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "attribute": {"enum": ["AXSelectedRows", "AXSelectedChildren"], "type": "string"},
                "element_id": {"minimum": 1, "type": "integer"},
                "limit": {"maximum": 100, "minimum": 1, "type": "integer"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "offset": {"minimum": 0, "type": "integer"},
            },
            "required": ["observation_id", "element_id"],
            "type": "object",
        }
    },
    "right_click": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "screen_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "x": {"minimum": 0, "type": "number"},
                "y": {"minimum": 0, "type": "number"},
            },
            "required": ["screen_id", "x", "y"],
            "type": "object",
        }
    },
    "say": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {"text": {"maxLength": 16384, "minLength": 1, "type": "string"}},
            "required": ["text"],
            "type": "object",
        }
    },
    "scroll": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "dx": {"maximum": 100, "minimum": -100, "type": "integer"},
                "dy": {"maximum": 100, "minimum": -100, "type": "integer"},
                "screen_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "x": {"minimum": 0, "type": "number"},
                "y": {"minimum": 0, "type": "number"},
            },
            "required": ["screen_id", "x", "y", "dy"],
            "type": "object",
        }
    },
    "scroll_element": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "amount": {"maximum": 10, "minimum": 1, "type": "integer"},
                "direction": {"enum": ["up", "down", "left", "right"], "type": "string"},
                "element_id": {"minimum": 1, "type": "integer"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
            },
            "required": ["observation_id", "element_id", "direction"],
            "type": "object",
        }
    },
    "select_many": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "element_ids": {"items": {"minimum": 1, "type": "integer"}, "maxItems": 100, "type": "array"},
                "mode": {"enum": ["replace", "add", "remove"], "type": "string"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
            },
            "required": ["observation_id", "element_ids", "mode"],
            "type": "object",
        }
    },
    "select_text_range": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {
                "element_id": {"minimum": 1, "type": "integer"},
                "end": {"minimum": 0, "type": "integer"},
                "observation_id": {"maxLength": 16384, "minLength": 1, "type": "string"},
                "occurrence": {"minimum": 0, "type": "integer"},
                "start": {"minimum": 0, "type": "integer"},
                "text": {"maxLength": 16384, "minLength": 1, "type": "string"},
            },
            "required": ["observation_id", "element_id"],
            "type": "object",
        }
    },
    "type_text": {
        "inputSchema": {
            "additionalProperties": False,
            "properties": {"text": {"maxLength": 16384, "minLength": 1, "type": "string"}},
            "required": ["text"],
            "type": "object",
        }
    },
}


def validate(name, args, track=None):
    definitions = AX1_BY_NAME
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

    if track == "ax":
        if name == "observe":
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
            elif (
                "start" not in args
                or "end" not in args
                or "occurrence" in args
                or args["end"] < args["start"]
            ):
                raise ValueError("Require start <= end, or text with optional occurrence")
