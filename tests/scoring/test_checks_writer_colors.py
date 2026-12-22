"""Colour families."""
from duplexcua.scoring.checks.writer_colors import COLOR_FAMILIES, is_blue


def test_blues_light_and_dark():
    assert all(is_blue(c) for c in (0x0000FF, 0x000080, 0x3465A4, 0xADD8E6, 0x2A6099))


def test_other_hues_greys_and_extremes_are_not_blue():
    assert not any(is_blue(c) for c in (0xFF0000, 0x00FF00, 0x800080, 0x00FFFF, 0x808080, 0xFFFFFF, 0x000000, 0x000020))


def test_only_colour_values_have_a_family():
    assert not any(is_blue(c) for c in (None, True, "255", 255.0, -1, 0x1000000))
    assert COLOR_FAMILIES["blue"] is is_blue
