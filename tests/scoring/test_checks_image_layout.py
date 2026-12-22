"""Layout comparison of two rendered pages."""
import base64
import struct
import zlib

import pytest

from duplexcua.scoring.checks.image_layout import compare_layout, decode_png, grid_signature, pixels

WIDTH, HEIGHT = 160, 120
WHITE, BLACK, RED = (255, 255, 255), (0, 0, 0), (220, 20, 20)


def sample(paint=None, width=WIDTH, height=HEIGHT) -> dict:
    """A white page; ``paint(x, y)`` returns the colour of a pixel or None for white."""
    data = bytearray()
    for y in range(height):
        for x in range(width):
            data += bytes((paint(x, y) if paint else None) or WHITE)
    return {"width": width, "height": height, "rgb24_hex": data.hex()}


def png(rows: list[bytes], width: int, colour_type: int, filters: list[int]) -> str:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + b"\0\0\0\0"
    raw = b"".join(bytes([f]) + row for f, row in zip(filters, rows))
    header = struct.pack(">IIBBBBB", width, len(rows), 8, colour_type, 0, 0, 0)
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw))
                            + chunk(b"IEND", b"")).decode()


def left_block(x, y):
    return BLACK if x < 40 and y < 40 else None


def test_a_page_agrees_with_itself_and_with_small_noise():
    page = sample(left_block)
    assert compare_layout(page, page) == (True, {"bad_tiles": []})
    noisy = sample(lambda x, y: BLACK if (x < 40 and y < 40) or (x, y) == (150, 100) else None)
    assert compare_layout(page, noisy)[0]


def test_lost_moved_or_recoloured_content_disagrees():
    page = sample(left_block)
    assert not compare_layout(page, sample())[0]
    assert not compare_layout(page, sample(lambda x, y: BLACK if x >= 120 and y >= 80 else None))[0]
    assert not compare_layout(page, sample(lambda x, y: RED if x < 40 and y < 40 else None))[0]
    ok, detail = compare_layout(sample(), page)
    assert not ok and detail["bad_tiles"]


def test_unreadable_samples_never_agree():
    page = sample(left_block)
    for broken in ({}, {"width": WIDTH, "height": HEIGHT, "rgb24_hex": "00"}, {"png_base64": "AAAA"}):
        ok, detail = compare_layout(page, broken)
        assert not ok and "missing_evidence" in detail
        assert not compare_layout(broken, page)[0]


def test_signature_has_six_fractions_per_tile():
    signature = grid_signature(sample(left_block))
    assert len(signature) == 16 * 12 and all(len(tile) == 6 for tile in signature)
    assert signature[0][0] == 1.0 and signature[-1] == [0.0] * 6


def test_png_filters_and_transparency():
    rgb = bytes((10, 20, 30, 40, 50, 60))
    for kind in (0, 1, 2, 3, 4):
        decoded = decode_png(png([rgb, rgb], 2, 2, [0, kind]))
        assert (decoded["width"], decoded["height"]) == (2, 2) and len(decoded["rgb24_hex"]) == 24
    assert decode_png(png([rgb], 2, 2, [1]))["rgb24_hex"] == bytes((10, 20, 30, 50, 70, 90)).hex()
    transparent = decode_png(png([bytes((0, 0, 0, 0, 0, 0, 0, 255))], 2, 6, [0]))
    assert transparent["rgb24_hex"] == bytes((255, 255, 255, 0, 0, 0)).hex()
    assert pixels({"png_base64": png([rgb], 2, 2, [0])}) == (2, 1, rgb)


def test_png_errors():
    with pytest.raises(ValueError):
        decode_png(base64.b64encode(b"not a png").decode())
    with pytest.raises(ValueError):
        decode_png(png([bytes(2)], 2, 0, [0]))
    with pytest.raises(ValueError):
        decode_png(png([bytes(6)], 2, 2, [7]))
