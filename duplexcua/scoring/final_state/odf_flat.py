"""Canonical form of a flat OpenDocument XML export, for comparing a document with an earlier copy of itself.

An editing session leaves marks that are not content: revision-session ids on paragraphs and spans, and
automatic styles that only wrap a parent style to carry such an id. ``normalized`` removes exactly those and
returns canonical XML, so two exports of an unchanged document are equal as strings.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

_OFFICE = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_STYLE = "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}"
_TEXT = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_REVISION_ATTRIBUTES = ("{http://openoffice.org/2009/office}rsid", "{http://openoffice.org/2009/office}paragraph-rsid",
                        _OFFICE + "rsid")
_SHELL_ATTRIBUTES = {_STYLE + "name", _STYLE + "family", _STYLE + "parent-style-name"}
_PARAGRAPH_TAGS = (_TEXT + "p", _TEXT + "h")
PARSE_ERRORS = (ET.ParseError, ValueError, TypeError)


def _blank(text: str | None) -> bool:
    return not (text or "").strip()


def _reference_family(node: ET.Element, attribute: str) -> str | None:
    """The style family an attribute refers to, when the attribute is a style reference we can rewrite."""
    if attribute == _TEXT + "style-name":
        if node.tag in _PARAGRAPH_TAGS:
            return "paragraph"
        if node.tag in (_TEXT + "span", _TEXT + "a"):
            return "text"
    if node.tag == _STYLE + "style" and attribute == _STYLE + "parent-style-name":
        return node.get(_STYLE + "family")
    return None


def _unwrap(parent: ET.Element, node: ET.Element) -> None:
    """Replace a span by its content, keeping text, children and tails in place."""
    index = list(parent).index(node)

    def append_text(value: str | None, previous: ET.Element | None) -> None:
        if previous is None:
            parent.text = (parent.text or "") + (value or "")
        else:
            previous.tail = (previous.tail or "") + (value or "")
    previous = parent[index - 1] if index else None
    append_text(node.text, previous)
    children = list(node)
    for offset, child in enumerate(children):
        parent.insert(index + offset, child)
    append_text(node.tail, children[-1] if children else previous)
    parent.remove(node)


def normalized(xml_text: str) -> str:
    """Canonical XML without revision ids and without the automatic styles that only alias a parent style.

    Raises one of ``PARSE_ERRORS`` on malformed XML, on two automatic styles with the same family and name,
    and on a cycle of aliases; the caller then keeps the export as it is.
    """
    root = ET.fromstring(xml_text, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True)))
    for node in root.iter():
        for attribute in _REVISION_ATTRIBUTES:
            node.attrib.pop(attribute, None)
    for node in root.iter():
        for child in list(node):
            if (isinstance(child.tag, str) and child.tag.startswith(_STYLE) and child.tag.endswith("-properties")
                    and not child.attrib and not len(child) and _blank(child.text) and _blank(child.tail)):
                node.remove(child)
    aliases: dict[tuple, str | None] = {}
    shells: list[tuple[ET.Element, ET.Element]] = []
    identities: set[tuple] = set()
    for container in root.iter(_OFFICE + "automatic-styles"):
        for node in container:
            if node.tag != _STYLE + "style":
                continue
            key = (node.get(_STYLE + "family"), node.get(_STYLE + "name"))
            if key in identities:
                raise ValueError("duplicate automatic style")
            identities.add(key)
            if (all(key) and not len(node) and _blank(node.text) and _blank(node.tail)
                    and set(node.attrib) <= _SHELL_ATTRIBUTES):
                aliases[key] = node.get(_STYLE + "parent-style-name")
                shells.append((container, node))

    def resolve(family: str | None, name: str | None) -> str | None:
        seen = set()
        while (family, name) in aliases:
            if name in seen:
                raise ValueError("cyclic automatic style")
            seen.add(name)
            name = aliases[(family, name)]
        return name
    for family, name in aliases:
        resolve(family, name)
    # An alias is removed only when every occurrence of its name is a reference of a known family.
    unsafe = set()
    for node in root.iter():
        for attribute, value in node.attrib.items():
            for key in aliases:
                if value != key[1] and key[1] not in value.split():
                    continue
                if node.tag == _STYLE + "style" and attribute == _STYLE + "name":
                    continue
                if value != key[1] or _reference_family(node, attribute) is None:
                    unsafe.add(key)
    for key in unsafe:
        aliases.pop(key)
    for parent, node in shells:
        if (node.get(_STYLE + "family"), node.get(_STYLE + "name")) in aliases:
            parent.remove(node)
    for node in root.iter():
        for attribute, value in list(node.attrib.items()):
            family = _reference_family(node, attribute)
            if (family, value) in aliases:
                resolved = resolve(family, value)
                if resolved:
                    node.set(attribute, resolved)
                else:
                    node.attrib.pop(attribute, None)

    def rewrite(parent: ET.Element) -> None:
        for node in list(parent):
            rewrite(node)
            family = "paragraph" if node.tag in _PARAGRAPH_TAGS else "text" if node.tag == _TEXT + "span" else None
            name = node.get(_TEXT + "style-name")
            if node.tag == _TEXT + "span" and not node.attrib:
                resolved = None
            elif family is None or (family, name) not in aliases:
                continue
            else:
                resolved = resolve(family, name)
            if resolved:
                node.set(_TEXT + "style-name", resolved)
            else:
                node.attrib.pop(_TEXT + "style-name", None)
                if family == "text" and not node.attrib:
                    _unwrap(parent, node)
    rewrite(root)
    return ET.canonicalize(ET.tostring(root, encoding="unicode"), rewrite_prefixes=True, with_comments=True)
