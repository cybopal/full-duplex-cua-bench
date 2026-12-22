"""Contact cards: the vCard text format and the card of a collected contact.

A collected contact carries its ``card`` as a list of properties ``[name, [[parameter, value], ...], value]``,
which is also what ``parse`` produces for each property of an exported vCard.
"""
from __future__ import annotations

import copy
from collections import Counter
from typing import Any, Iterator, Mapping, Sequence

from .plain_text import file_bytes
from .record_changes import bag, property_name
from .registry import Check, check, register
from .sections import collected

VCARD = "VCARD"
# Properties that change whenever a card is written.
VOLATILE_PROPERTIES = frozenset({"DTSTAMP", "LAST-MODIFIED", "CREATED", "PRODID", "REV", "SEQUENCE"})
# Properties an export adds to, or derives from, the card a contact shows.
EXPORT_ONLY_PROPERTIES = frozenset({"UID", "X-ABUID", "VERSION", "FN"})
_DEFAULT_EMAIL_TYPES = frozenset({"internet", "pref"})


def split_unquoted(text: str, separator: str) -> list[str]:
    """Split at ``separator`` outside double quotes and not after a backslash."""
    parts, start, quoted, escaped = [], 0, False, False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            quoted = not quoted
        if char == separator and not quoted:
            parts.append(text[start:index])
            start = index + 1
    if quoted:
        raise ValueError("unclosed quoted parameter")
    return parts + [text[start:]]


def parse(raw: bytes | str, kind: str = VCARD) -> list[dict[str, Any]]:
    """The components of a content-line export (vCard, iCalendar), each ``{"kind", "properties",
    "children"}``. Raises on malformed text or when a top-level component is not of ``kind``."""
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    if "\0" in text:
        raise ValueError("NUL in text export")
    lines: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith((" ", "\t")):
            if not lines:
                raise ValueError("folded line without a content line")
            lines[-1] += line[1:]
        elif line:
            lines.append(line)
    roots: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    for line in lines:
        pieces = split_unquoted(line, ":")
        if len(pieces) < 2:
            raise ValueError("malformed content line")
        head, value = split_unquoted(pieces[0], ";"), ":".join(pieces[1:])
        name, parameters = head[0].upper(), []
        for part in head[1:]:
            if "=" not in part:
                raise ValueError("parameter without a value")
            key, parameter_value = part.split("=", 1)
            parameters.append((key.upper(), parameter_value.strip('"')))
        if name == "BEGIN":
            node: dict[str, Any] = {"kind": value.upper(), "properties": [], "children": []}
            (stack[-1]["children"] if stack else roots).append(node)
            stack.append(node)
        elif name == "END":
            if not stack or stack[-1]["kind"] != value.upper():
                raise ValueError("unbalanced component")
            stack.pop()
        else:
            if not stack:
                raise ValueError("property outside a component")
            stack[-1]["properties"].append([name, sorted(parameters), value])
    if stack or not roots or any(node["kind"] != kind for node in roots):
        raise ValueError("missing or unexpected component")
    return roots


def stable_properties(node: Mapping[str, Any], omit: frozenset[str] = frozenset()) -> list[Any]:
    """The properties of a parsed component without the volatile ones and those of ``omit``."""
    return [entry for entry in node["properties"] if entry[0] not in VOLATILE_PROPERTIES | omit]


def without_serialisation_defaults(card: Sequence[Any]) -> Counter:
    """A card as a multiset of properties, without the parameters an application adds on its own.

    A card's only telephone number may be marked preferred, and its only e-mail address may be marked as an
    internet address or as preferred; other parameters are kept.
    """
    card = copy.deepcopy(card)

    def named(entry: Sequence[Any], name: str) -> bool:
        return property_name(entry) == name
    if sum(named(entry, "TEL") for entry in card) == 1:
        for entry in card:
            if named(entry, "TEL"):
                entry[1] = [pair for pair in entry[1] if not (pair[0].upper() == "TYPE" and pair[1].lower() == "pref")]
    if sum(named(entry, "EMAIL") for entry in card) == 1:
        for entry in card:
            if not named(entry, "EMAIL"):
                continue
            parameters = []
            for key, value in entry[1]:
                if key.upper() == "TYPE":
                    kept = [part for part in value.split(",") if part.lower() not in _DEFAULT_EMAIL_TYPES]
                    if not kept:
                        continue
                    value = ",".join(kept)
                parameters.append([key, value])
            entry[1] = parameters
    return bag(card)


@register("contacts.exported_card")
def exported_card(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``export_file_present``: the file ``output`` exists. When it does, a check named by
    ``export_check``: it is a vCard export of exactly one card, the current card of the one contact named
    ``export_contact_name``.

    Parameters: ``section``, ``output``, ``export_contact_name``, ``export_check``. Raises when the file is
    not a vCard export or the section lists no files or contacts.
    """
    data = collected(state, params).data
    files, output = data["files"], params["output"]
    yield check("export_file_present", output in files)
    if output not in files:
        return
    exported = [stable_properties(card, EXPORT_ONLY_PROPERTIES) for card in parse(file_bytes(files[output]))]
    current = [item["card"] for item in data["items"] if item["name"] == params["export_contact_name"]]
    yield check(params["export_check"],
                len(exported) == len(current) == 1 and bag(exported[0]) == bag(current[0]))
