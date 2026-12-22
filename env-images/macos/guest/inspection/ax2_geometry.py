"""Text-only geometry in exactly the hybrid profile's bounded pixel coordinate space."""

from .ax_core import AXError
from .screen import from_native_rect, to_native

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


def element_geometry(backend, node, screen):
    reason = None
    try:
        bounds = from_native_rect(screen, backend.geometry(node))
    except Exception as exc:
        bounds = None
        reason = "geometry read failed: " + type(exc).__name__
    if bounds is None:
        reason = reason or "AXPosition/AXSize missing, undecodable, or invalid"
        intersection = "unknown"
    else:
        x, y, w, h = (bounds[k] for k in ("x", "y", "width", "height"))
        if not w or not h:
            intersection = "empty"
        elif x + w <= 0 or y + h <= 0 or x >= screen["width"] or y >= screen["height"]:
            intersection = "outside"
        elif x < 0 or y < 0 or x + w > screen["width"] or y + h > screen["height"]:
            intersection = "partial"
        else:
            intersection = "inside"
    hidden = None
    if hasattr(backend, "attr"):
        try:
            value = backend.attr(node, "AXHidden")
            hidden = value if isinstance(value, bool) else None
        except Exception:
            pass
    return {
        "bounds": bounds,
        "geometry_status": "available" if bounds is not None else "unavailable",
        "geometry_reason": reason,
        "visibility": {
            "main_display_intersection": intersection,
            "ax_hidden": hidden,
            "occlusion": "unknown",
        },
    }


def drag_coordinates(screen, source, target, placement, axis="vertical"):
    for item in (source, target):
        bounds = item["bounds"]
        if bounds is None:
            raise AXError(
                "AX_GEOMETRY_UNAVAILABLE", "Source and target both require AXPosition/AXSize; observe again"
            )
        if bounds["width"] <= 0 or bounds["height"] <= 0:
            raise AXError("AX_GEOMETRY_UNUSABLE", "Cannot drag a zero-size element")
        if item["visibility"]["ax_hidden"] is True:
            raise AXError("AX_ELEMENT_HIDDEN", "Application reports source or target hidden")
    a, b = source["bounds"], target["bounds"]
    start = (a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
    end = [b["x"] + b["width"] / 2, b["y"] + b["height"] / 2]
    if placement != "inside":
        index, origin, extent = (0, b["x"], b["width"]) if axis == "horizontal" else (1, b["y"], b["height"])
        inset = min(1, extent / 4)
        end[index] = origin + (inset if placement == "before" else extent - inset)
    native_start = to_native(screen, screen["screen_id"], *start)
    native_end = to_native(screen, screen["screen_id"], *end)
    return (
        {"screen_id": screen["screen_id"], "x": start[0], "y": start[1], "to_x": end[0], "to_y": end[1]},
        native_start,
        native_end,
    )
