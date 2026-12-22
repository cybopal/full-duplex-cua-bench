"""Builders of invented Impress states for the ``impress.*`` check tests."""
import copy

from duplexcua.scoring.checks import registry
# Importing the modules registers their check functions.
from duplexcua.scoring.checks import (impress_deck, impress_image, impress_layout, impress_pdf,  # noqa: F401
                                      impress_saved, impress_slide, impress_workspace)

DECK = "/work/Deck.odp"
TITLES = ["Intro", "Plan", "Numbers", "End"]
PAGE = (20000, 10000)
RUNNER = registry.RegistryRunner()


def shape(kind="TitleTextShape", text="", x=1000, y=400, w=18000, h=1600, **more):
    return {"shape_type": f"com.sun.star.presentation.{kind}", "name": f"{kind} 1", "text": text,
            "pos": {"x": x, "y": y}, "size": {"w": w, "h": h}, "rotate_angle": 0, "char_height_pt": 32.0,
            "char_color": 0, "char_font_name": "Sans", "char_weight": 100.0, "char_posture": 0, **more}


def slide(title, body=None, notes="", **more):
    body = f"About {title.lower()}" if body is None else body
    return {"title": title, "bodies": [body], "notes": notes, "layout": 1, "visible": True, "change": 0,
            "transition_type": 0, "transition_duration": 0.0, "animations": [],
            "width_100mm": PAGE[0], "height_100mm": PAGE[1],
            "shapes": [shape(text=title), shape("OutlinerShape", body, y=2340, w=8784, h=5800, char_height_pt=20.0),
                       shape("RectangleShape", "", x=17000, y=9000, w=500, h=500, name="Marker")], **more}


def deck(titles=TITLES, url="file://" + DECK, **more):
    return {"url": url, "modified": False, "slides": [slide(title) for title in titles], **more}


def state(*documents, initial=(), **more):
    """A final state with the open ``documents``; ``initial``: the documents open before the trial."""
    collected = {"uno": {"documents": list(documents)}, "workspace_files": {}, "extra_files": {}, "pdfs": {}, **more}
    if initial is not None:
        collected["initial"] = {"uno": {"documents": copy.deepcopy(list(initial))}, "workspace_files": {}}
    return collected


def run(fn, collected, **params):
    """``{check name: ok}`` of one entry, in emission order."""
    result = RUNNER.run("impress", collected, [{"fn": fn, "params": params}], "")
    return {item["name"]: item["ok"] for item in result["checks"]}


def checks(fn, collected, **params):
    return RUNNER.run("impress", collected, [{"fn": fn, "params": params}], "")["checks"]


def raster(left, right, top, bottom, width=160, height=120):
    """A rendered page: white, with a black rectangle."""
    black, white = bytes(3), bytes([255] * 3)
    data = b"".join(black if left <= x < right and top <= y < bottom else white
                    for y in range(height) for x in range(width))
    return {"width": width, "height": height, "rgb24_hex": data.hex()}
