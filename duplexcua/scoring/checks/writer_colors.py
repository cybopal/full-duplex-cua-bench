"""Named colour families of character colours (``0xRRGGBB`` integers)."""
from __future__ import annotations

import colorsys
from typing import Any, Callable

_MAX_COLOR = 0xFFFFFF
_BLUE_HUES = (194, 250)
_MIN_SATURATION = 0.40
_MIN_BLUE_LIGHTNESS = 0.15


def _hue_lightness_saturation(color: Any) -> tuple[float, float, float] | None:
    """Hue in degrees, lightness and saturation (0..1) of a colour; None for anything but a colour value."""
    if not isinstance(color, int) or isinstance(color, bool) or not 0 <= color <= _MAX_COLOR:
        return None
    red, green, blue = (color >> 16) & 255, (color >> 8) & 255, color & 255
    hue, lightness, saturation = colorsys.rgb_to_hls(red / 255, green / 255, blue / 255)
    return hue * 360, lightness, saturation


def is_blue(color: Any) -> bool:
    """A blue, light blues included: hue 194 to 250 degrees, saturation at least 40 %, lightness at least
    15 % and not white."""
    components = _hue_lightness_saturation(color)
    if components is None:
        return False
    hue, lightness, saturation = components
    return (_BLUE_HUES[0] <= hue <= _BLUE_HUES[1] and saturation >= _MIN_SATURATION
            and _MIN_BLUE_LIGHTNESS <= lightness < 1)


COLOR_FAMILIES: dict[str, Callable[[Any], bool]] = {"blue": is_blue}
