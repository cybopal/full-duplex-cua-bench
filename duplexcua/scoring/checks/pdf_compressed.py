"""Check of a run of pages saved as a new PDF and saved again as a smaller one."""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .image_layout import compare_layout
from .pdf_records import (created, current, declared_page_count, has_pages, initial, is_document, original,
                          page_text)
from .registry import Check, check, register


def _size(record: Any) -> int:
    return int(record.get("size", 0)) if isinstance(record, dict) else 0


def _has_graphics(record: Mapping[str, Any]) -> bool:
    return (bool(record.get("has_vector_or_image_graphics", False))
            and all(bool(page.get("has_color_graphics", False)) for page in record["pages"]))


@register("pdf.compressed_extract")
def compressed_extract(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Checks, named by ``names``, on the PDF created at ``excerpt_path`` from ``page_count`` pages of the
    one at ``source_path`` starting at ``first_page``, and on its smaller copy created at ``compressed_path``:

    ``excerpt_exists``, ``compressed_exists``   each is a PDF of ``page_count`` pages
    ``size``      the copy is smaller than the excerpt and at most ``max_bytes`` long
    ``layout``    every page of both files keeps the rendered layout of its source page
    ``content``   every page of both files has the text of its source page and, with ``require_graphics``,
                  the copy still has graphics, in colour on every page

    The source pages are the initial ones when the initial record reaches the last of them, else the current
    ones. When the source or either file does not list the pages, ``layout`` is not emitted and ``content``
    fails.
    """
    names, count, first = params["names"], params["page_count"], params["first_page"] - 1
    document = current(state, params["source_path"])
    before = initial(state, params["source_path"])
    excerpt = created(state, params["excerpt_path"])
    compressed = created(state, params["compressed_path"])
    max_bytes = int(params["max_bytes"])
    yield check(names["excerpt_exists"], is_document(excerpt, count), declared_page_count(excerpt))
    yield check(names["compressed_exists"], is_document(compressed, count), declared_page_count(compressed))
    excerpt_size, compressed_size = _size(excerpt), _size(compressed)
    smaller = excerpt_size > 0 and compressed_size > 0 and compressed_size < excerpt_size
    yield check(names["size"], smaller and 0 < compressed_size <= max_bytes,
                {"excerpt_size": excerpt_size, "compressed_size": compressed_size, "max_bytes": max_bytes,
                 "smaller": smaller})
    source = original(before, document, first + count)
    if not (isinstance(source, dict) and len(source.get("pages") or []) >= first + count
            and has_pages(excerpt, count) and has_pages(compressed, count)):
        yield check(names["content"], False, "the pages are missing")
        return
    outputs = (excerpt, compressed)
    texts_kept = [all(page_text(output["pages"][i]) == page_text(source["pages"][first + i]) for i in range(count))
                  for output in outputs]
    graphics_kept = _has_graphics(compressed) if params["require_graphics"] else True
    layouts = [compare_layout(source["pages"][first + i].get("raster", {}), output["pages"][i].get("raster", {}))
               for output in outputs for i in range(count)]
    yield check(names["layout"], all(ok for ok, _ in layouts), [detail for _, detail in layouts])
    yield check(names["content"], all(texts_kept) and graphics_kept,
                {"texts_kept": texts_kept, "graphics_kept": graphics_kept})
