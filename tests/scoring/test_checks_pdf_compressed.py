"""An excerpt of a PDF and its smaller copy."""
import pytest

from duplexcua.scoring.checks import pdf_compressed  # noqa: F401 - registers the checks
from tests.scoring.pdf_support import page, pdf, run, state

SOURCE, EXCERPT, SMALL = "/d/Atlas.pdf", "/d/Maps.pdf", "/d/Maps Small.pdf"
NAMES = {"excerpt_exists": "maps_exist", "compressed_exists": "small_exists", "size": "small_enough",
         "layout": "maps_look_the_same", "content": "maps_complete"}
PARAMS = {"source_path": SOURCE, "excerpt_path": EXCERPT, "compressed_path": SMALL, "max_bytes": 1000,
          "first_page": 2, "page_count": 2, "require_graphics": True, "names": NAMES}
ALL = {name: True for name in NAMES.values()}
WHITE, RED = "ffffff", "ff0000"


def raster(*pixels):
    """A four-pixel-wide sample with the given pixels in its first row, white elsewhere."""
    rows = "".join(pixels) + WHITE * (4 - len(pixels)) + WHITE * 12
    return {"width": 4, "height": 4, "rgb24_hex": rows}


def chart(number, picture=None, colour=True):
    return page(f"Map {number}", raster=picture or raster(RED, RED), has_color_graphics=colour)


def atlas():
    return pdf(page("Cover"), chart(1), chart(2), page("Index"))


def maps(size, first=None, second=None, graphics=True):
    return pdf(first or chart(1), second or chart(2), size=size, has_vector_or_image_graphics=graphics)


def checks(excerpt=maps(2000), small=maps(900), final=atlas(), initial=atlas(), **params):
    records = {SOURCE: final, EXCERPT: excerpt, SMALL: small}
    collected = state({path: record for path, record in records.items() if record is not None},
                      None if initial is None else {SOURCE: initial})
    return run("pdf.compressed_extract", collected, {**PARAMS, **params})


def failing(**arguments):
    return sorted(name for name, ok in checks(**arguments).items() if not ok)


def test_excerpt_and_smaller_copy():
    assert checks() == ALL and list(checks()) == list(NAMES.values())
    assert checks(initial=None) == ALL


def test_size():
    assert failing(small=maps(2000)) == ["small_enough"]
    assert failing(small=maps(1001), excerpt=maps(5000)) == ["small_enough"]
    assert failing(small=maps(1000), excerpt=maps(5000)) == []
    assert failing(small=maps(0)) == ["small_enough"]
    assert failing(small=maps(900), max_bytes="1000") == []
    missing_size = maps(900)
    del missing_size["size"]
    assert failing(small=missing_size) == ["small_enough"]


def test_existence():
    assert failing(excerpt={**maps(2000), "is_pdf_header": False}) == ["maps_exist"]
    assert failing(small={**maps(900), "page_count": 3}) == ["small_exists"]


def test_missing_pages_fail_the_content_and_skip_the_layout():
    assert checks(small=None) == {"maps_exist": True, "small_exists": False, "small_enough": False,
                                  "maps_complete": False}
    assert checks(excerpt=pdf(chart(1), size=2000)) == {"maps_exist": False, "small_exists": True,
                                                        "small_enough": True, "maps_complete": False}
    assert "maps_look_the_same" not in checks(final=pdf(page("Cover")), initial=None)
    assert "maps_look_the_same" not in checks(final=None, initial=None)


def test_content():
    assert failing(small=maps(900, second=chart(3))) == ["maps_complete"]
    assert failing(excerpt=maps(2000, first=chart(2), second=chart(1))) == ["maps_complete"]
    assert failing(small=maps(900, graphics=False)) == ["maps_complete"]
    assert failing(small=maps(900, second=chart(2, colour=False))) == ["maps_complete"]
    assert failing(small=maps(900, graphics=False), require_graphics=False) == []
    # The excerpt itself needs no graphics flags.
    assert failing(excerpt=maps(2000, graphics=False, first=chart(1, colour=False))) == []


def test_layout():
    assert failing(small=maps(900, first=chart(1, raster()))) == ["maps_look_the_same"]
    assert failing(excerpt=maps(2000, second=chart(2, {"width": 4}))) == ["maps_look_the_same"]
    # The initial source is the reference when it reaches the pages, else the current one.
    changed = pdf(page("Cover"), chart(1, raster()), chart(2), page("Index"))
    assert failing(final=changed) == []
    assert failing(final=changed, initial=pdf(page("Cover"))) == ["maps_look_the_same"]


def test_unreadable_records_are_errors():
    with pytest.raises(AttributeError):
        checks(excerpt="broken")
    with pytest.raises(ValueError):
        checks(small={**maps(900), "size": "large"})
    with pytest.raises(TypeError):
        checks(small={**maps(900), "size": None})
    with pytest.raises(AttributeError):
        checks(small=pdf(chart(1), "broken", size=900))
