"""Geometry for native input and accessibility bounds."""

import hashlib
import json
import math
from .ax_core import AXError

MAX_WIDTH = 1600
MAX_HEIGHT = 1000
MAX_PNG_BYTES = 2 * 1024 * 1024
MAX_NATIVE_PIXELS = 32 * 1024 * 1024


def screen_geometry(display):
    x, y, width, height = display["bounds"]
    nw, nh = display["native_size"]
    if (
        not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y, width, height, nw, nh))
        or min(width, height, nw, nh) <= 0
        or nw * nh > MAX_NATIVE_PIXELS
    ):
        raise AXError("SCREEN_LIMIT", "Invalid or oversized main display")
    scale = min(1, MAX_WIDTH / nw, MAX_HEIGHT / nh)
    w, h = max(1, int(nw * scale)), max(1, int(nh * scale))
    identity = [display["display_id"], x, y, width, height, nw, nh, w, h]
    return {
        "screen_id": hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24],
        "display_id": display["display_id"],
        "scope": "main display only",
        "coordinate_system": "returned image pixels; origin top-left; +x right; +y down",
        "width": w,
        "height": h,
        "native_width": nw,
        "native_height": nh,
        "display_bounds_points": {"x": x, "y": y, "width": width, "height": height},
        "points_per_pixel_x": width / w,
        "points_per_pixel_y": height / h,
        "max_png_bytes": MAX_PNG_BYTES,
        "max_width": MAX_WIDTH,
        "max_height": MAX_HEIGHT,
    }


def to_native(screen, screen_id, x, y):
    if screen_id != screen["screen_id"]:
        raise AXError("STALE_SCREEN", "Display configuration changed; screenshot/observe again")
    if not (0 <= x < screen["width"] and 0 <= y < screen["height"]):
        raise AXError("OUT_OF_SCREEN", "Coordinates must lie inside the returned image")
    bounds = screen["display_bounds_points"]
    return (bounds["x"] + x * screen["points_per_pixel_x"], bounds["y"] + y * screen["points_per_pixel_y"])


def from_native_rect(screen, rect):
    if rect is None or len(rect) != 4 or not all(type(v) in (int, float) and math.isfinite(v) for v in rect):
        return None
    x, y, w, h = rect
    if w < 0 or h < 0:
        return None
    b = screen["display_bounds_points"]
    sx, sy = screen["points_per_pixel_x"], screen["points_per_pixel_y"]
    return {"x": (x - b["x"]) / sx, "y": (y - b["y"]) / sy, "width": w / sx, "height": h / sy}
