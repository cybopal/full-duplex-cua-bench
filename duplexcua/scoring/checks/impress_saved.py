"""A saved presentation read from its file, independently of the open document, and the checks of a copy
saved under a new name.

``workspace_files[<name>]["content_xml"]`` holds the content XML of a saved OpenDocument presentation.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any, Iterator, Mapping

from .guest_files import url_is_path
from .impress_documents import COPY_NAMES, copy_document, copy_files, workspace_files
from .registry import Check, check, register

PRESENTATION_FORMATS = ("application/vnd.oasis.opendocument.presentation", "flat_odf_presentation")
_NAMESPACES = {"draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
               "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
               "pres": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0",
               "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0"}
_SPACE_COUNT = "{" + _NAMESPACES["text"] + "}c"
_PLACEHOLDER_CLASS = "{" + _NAMESPACES["pres"] + "}class"
_UNREADABLE = (ET.ParseError, TypeError, ValueError)


def _text(node: ET.Element) -> str:
    name = node.tag.rsplit("}", 1)[-1]
    if name == "s":
        return " " * int(node.get(_SPACE_COUNT, "1"))
    if name in ("line-break", "tab"):
        return "\n" if name == "line-break" else "\t"
    return (node.text or "") + "".join(_text(child) + (child.tail or "") for child in node)


def saved_slides(content_xml: str) -> list[dict[str, Any]]:
    """``[{"title", "texts"}]`` per page of a presentation's content XML; ``texts`` are the non-empty texts
    of its shapes with white space collapsed. Speaker notes are not read."""
    slides = []
    for page in ET.fromstring(content_xml).findall(".//office:presentation/draw:page", _NAMESPACES):
        title, texts = "", []
        for shape in page:
            if shape.tag.endswith("}notes"):
                continue
            text = "\n".join(_text(paragraph) for paragraph in shape.findall(".//text:p", _NAMESPACES))
            if shape.get(_PLACEHOLDER_CLASS) == "title":
                title = text
            if text.strip():
                texts.append(" ".join(text.split()))
        slides.append({"title": title, "texts": texts})
    return slides


def saved_matches_open(file: Mapping[str, Any], document: Mapping[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Whether the saved file has the open document's slides: as many, each with the same title and the same
    shape texts. A file that cannot be read never matches."""
    try:
        saved = saved_slides(file.get("content_xml", ""))
        slides = document.get("slides", [])
        if len(saved) != len(slides) or not saved:
            return False, {"reason": "saved page count differs"}
        differing = []
        for number, (on_disk, live) in enumerate(zip(saved, slides), start=1):
            texts = [" ".join(shape.get("text", "").split()) for shape in live.get("shapes", [])
                     if shape.get("text", "").strip()]
            if on_disk["title"] != live.get("title", "") or sorted(on_disk["texts"]) != sorted(texts):
                differing.append(number)
        return not differing, {"bad_pages": differing}
    except _UNREADABLE as error:
        return False, {"missing_evidence": str(error)}


@register("impress.copy_saved")
def copy_saved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Three checks about a copy saved as one of ``copy_names`` (``impress_documents``).

    ``copy_file_created``                   exactly one file of the directory has such a name, and it is a
                                            presentation
    ``copy_saved_content_matches_live``     that file holds what the open copy shows, and the copy has no
                                            unsaved change
    ``copy_doc_open``                       the copy is open
    """
    files = workspace_files(state)
    saved = copy_files(files, params[COPY_NAMES])
    formats = {name: (files.get(name) or {}).get("format") for name in saved}
    yield check("copy_file_created", len(saved) == 1 and str(formats[saved[0]] or "") in PRESENTATION_FORMATS,
                formats)
    document = copy_document(state, params)
    matches, detail = saved_matches_open(files.get(saved[0], {}) if len(saved) == 1 else {}, document or {})
    yield check("copy_saved_content_matches_live",
                matches and document is not None and document.get("modified") is False, detail)
    active = (state.get("uno") or {}).get("active_url") or ""
    is_active = (not active) or (document is not None and url_is_path(active, document.get("url", "")))
    open_urls = [other.get("url") for other in (state.get("uno") or {}).get("documents", [])]
    yield check("copy_doc_open", document is not None, {"active": is_active, "open": open_urls})
