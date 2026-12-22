"""Comparing two rendered pages by layout: where there is ink, colour and edges, not pixel by pixel.

A *raster sample* is ``{"width", "height", "rgb24_hex"}`` (row-major 8-bit RGB) or ``{"png_base64"}`` (a
non-interlaced 8-bit RGB or RGBA PNG; transparency is composed over white). The page is divided into a grid of
tiles; each tile is described by six fractions of its pixels: inked, coloured, lying on a horizontal edge, and
predominantly red, green or blue. Two pages agree when every fraction that is noticeable in the reference is
kept within bounds in the other page and no fraction that is absent in the reference becomes prominent.
"""
from __future__ import annotations

import base64
import struct
import zlib
from typing import Any, Mapping

GRID_COLUMNS, GRID_ROWS = 16, 12
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS_BY_COLOUR_TYPE = {2: 3, 6: 4}
_WHITE = 255
# A pixel is inked below this brightness, coloured or on an edge above this channel spread.
INK_BELOW, SPREAD_ABOVE, DOMINANT_BY = 230, 35, 20
# A fraction of the reference counts from NOTICEABLE on and must stay within [KEPT_SHARE, GROWN_SHARE] times
# itself (or within GROWN_BY above itself); a fraction below ABSENT must not exceed APPEARED in the other page.
NOTICEABLE, KEPT_SHARE, GROWN_SHARE, GROWN_BY = 0.015, 0.55, 1.8, 0.08
ABSENT, APPEARED = 0.005, 0.10
MAX_REPORTED_TILES = 30
_UNREADABLE = (ValueError, KeyError, TypeError)


def _unfiltered_row(kind: int, row: bytearray, previous: bytearray, channels: int) -> bytearray:
    for i in range(len(row)):
        left = row[i - channels] if i >= channels else 0
        up = previous[i]
        up_left = previous[i - channels] if i >= channels else 0
        if kind == 1:
            predicted = left
        elif kind == 2:
            predicted = up
        elif kind == 3:
            predicted = (left + up) // 2
        elif kind == 4:
            estimate = left + up - up_left
            distances = [abs(estimate - left), abs(estimate - up), abs(estimate - up_left)]
            predicted = (left, up, up_left)[distances.index(min(distances))]
        elif kind == 0:
            predicted = 0
        else:
            raise ValueError("PNG filter")
        row[i] = (row[i] + predicted) & 255
    return row


def decode_png(encoded: str) -> dict[str, Any]:
    """The raster sample of a base64-encoded PNG. Raises ``ValueError`` for anything but non-interlaced
    8-bit RGB or RGBA."""
    raw = base64.b64decode(encoded)
    if raw[:8] != PNG_SIGNATURE:
        raise ValueError("Not PNG")
    position, parts = 8, []
    while position < len(raw):
        length = struct.unpack(">I", raw[position:position + 4])[0]
        kind = raw[position + 4:position + 8]
        data = raw[position + 8:position + 8 + length]
        position += 12 + length
        if kind == b"IHDR":
            width, height, depth, colour, _, _, interlace = struct.unpack(">IIBBBBB", data)
        if kind == b"IDAT":
            parts.append(data)
        if kind == b"IEND":
            break
    channels = _CHANNELS_BY_COLOUR_TYPE.get(colour)
    if not channels or depth != 8 or interlace:
        raise ValueError("Need noninterlaced RGB(A)8")
    data = zlib.decompress(b"".join(parts))
    stride = width * channels
    previous, out = bytearray(stride), bytearray()
    for y in range(height):
        offset = y * (stride + 1)
        row = _unfiltered_row(data[offset], bytearray(data[offset + 1:offset + 1 + stride]), previous, channels)
        for i in range(0, stride, channels):
            alpha = row[i + 3] if channels == 4 else _WHITE
            out.extend((value * alpha + _WHITE * (_WHITE - alpha)) // _WHITE for value in row[i:i + 3])
        previous = row
    return {"width": width, "height": height, "rgb24_hex": out.hex()}


def pixels(sample: Mapping[str, Any]) -> tuple[int, int, bytes]:
    """``(width, height, RGB bytes)`` of a raster sample. Raises ``ValueError`` when it holds no full image."""
    if sample.get("png_base64"):
        sample = decode_png(sample["png_base64"])
    width, height = int(sample.get("width", 0)), int(sample.get("height", 0))
    data = bytes.fromhex(sample.get("rgb24_hex", ""))
    if not width or not height or len(data) != width * height * 3:
        raise ValueError("Missing RGB pixels")
    return width, height, data


def grid_signature(sample: Mapping[str, Any], columns: int = GRID_COLUMNS, rows: int = GRID_ROWS) -> list[list[float]]:
    """Per tile, row-major: the fractions of inked, coloured, edge, red, green and blue pixels."""
    width, height, data = pixels(sample)
    tiles = []
    for tile_y in range(rows):
        for tile_x in range(columns):
            ink = coloured = edge = red = green = blue = count = 0
            for y in range(tile_y * height // rows, (tile_y + 1) * height // rows):
                for x in range(tile_x * width // columns, (tile_x + 1) * width // columns):
                    i = (y * width + x) * 3
                    r, g, b = data[i:i + 3]
                    count += 1
                    ink += min(r, g, b) < INK_BELOW
                    coloured += max(r, g, b) - min(r, g, b) > SPREAD_ABOVE
                    red += r > max(g, b) + DOMINANT_BY
                    green += g > max(r, b) + DOMINANT_BY
                    blue += b > max(r, g) + DOMINANT_BY
                    if x + 1 < width:
                        edge += max(abs(data[i + k] - data[i + 3 + k]) for k in range(3)) > SPREAD_ABOVE
            tiles.append([value / max(count, 1) for value in (ink, coloured, edge, red, green, blue)])
    return tiles


def compare_layout(reference: Mapping[str, Any], actual: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Whether ``actual`` keeps the layout of ``reference``, with the offending tiles (or why a sample could
    not be read) as supporting detail. An unreadable sample never agrees."""
    try:
        bad = []
        for tile, (wanted, found) in enumerate(zip(grid_signature(reference), grid_signature(actual))):
            for measure, (x, y) in enumerate(zip(wanted, found)):
                lost_or_grown = x >= NOTICEABLE and (y < x * KEPT_SHARE or y > max(x * GROWN_SHARE, x + GROWN_BY))
                if lost_or_grown or (x < ABSENT and y > APPEARED):
                    bad.append((tile, measure, round(x, 4), round(y, 4)))
        return not bad, {"bad_tiles": bad[:MAX_REPORTED_TILES]}
    except _UNREADABLE as error:
        return False, {"missing_evidence": str(error)}
