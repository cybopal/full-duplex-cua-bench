"""Record collections before and after a task: the declared changes and the comparison with what was found.

A section holds *collections* of records (``items``, ``groups``, ...): lists of mappings, or of plain values.
A task declares its goal as ``changes`` to the initial collections::

    {"collection": "items", "add": <record or value>}
    {"collection": "items", "key": "title", "value": "...", "remove": true}
    {"collection": "items", "key": "title", "value": "...", "set": {field: value}, "card_changes": {property: value}}

``key``/``value`` address exactly one initial record (without ``key`` the record equals ``value``).
``card_changes`` replaces the value of one property of the record's ``card`` (a vCard property list).
A record's ``members`` are names in a declaration and record ids in a state that gives its ``items`` ids.

The final collection must equal the expected one as a multiset of records. Only the fields a change asked
for may deviate from the expected text, and only within the tier the task declares for that text.
"""
from __future__ import annotations

import copy
import json
from collections import Counter
from typing import Any, Iterable, Mapping, Sequence

from .declared_tiers import DeclaredTiers
from .plain_text import unix_newlines

IDENTITY_FIELDS = ("title", "label", "name")
GROUPS = "groups"
# Fields whose value is a list in which the order carries no meaning.
UNORDERED_FIELDS = ("card", "members", "days")
# Card properties whose requested text may be matched within its tier.
_TIERED_CARD_PROPERTIES = ("ORG", "NOTE")
_ESCAPED_LINE_BREAK = r"\n"


def canonical_json(value: Any) -> str:
    """JSON text that is the same for equal values, whatever their key order."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def bag(values: Iterable[Any]) -> Counter:
    """The values as a multiset, whatever their key order."""
    return Counter(canonical_json(value) for value in values)


def addresses(row: Any, key: str | None, value: Any) -> bool:
    """Whether ``key``/``value`` of a change address ``row``."""
    return row.get(key) == value if key else row == value


def property_name(entry: Sequence[Any]) -> str:
    """The name of a card property without its group prefix (``item1.EMAIL`` -> ``EMAIL``)."""
    return entry[0].split(".")[-1]


def ids_by_name(data: Mapping[str, Any]) -> dict[str, Any]:
    """``{name: id}`` of the section's ``items`` when every item has an id, else nothing."""
    items = data.get("items", [])
    return {item["name"]: item["id"] for item in items} if all("id" in item for item in items) else {}


def with_member_ids(row: Mapping[str, Any], ids: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of ``row`` whose ``members`` are ids where the name has one, sorted."""
    row = copy.deepcopy(row)
    if "members" in row:
        row["members"] = sorted(ids.get(member, member) for member in row["members"])
    return row


def expected_collections(initial: Mapping[str, Any], changes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The initial section with the changes applied. Raises when a change does not address exactly one
    record, or a card property it replaces does not occur exactly once."""
    expected = copy.deepcopy(initial)
    ids = ids_by_name(initial)
    for change in changes:
        rows = expected.setdefault(change["collection"], [])
        if "add" in change:
            added = change["add"]
            rows.append(with_member_ids(added, ids) if isinstance(added, dict) else added)
            continue
        hits = [row for row in rows if addresses(row, change["key"], change["value"])]
        if len(hits) != 1:
            raise ValueError("a change must address exactly one initial record")
        row = hits[0]
        if change.get("remove"):
            rows.remove(row)
            continue
        row.update(with_member_ids(change.get("set", {}), ids))
        for name, value in change.get("card_changes", {}).items():
            entries = [entry for entry in row["card"] if property_name(entry) == name]
            if len(entries) != 1:
                raise ValueError("a changed card property must occur exactly once")
            entries[0][2] = value.replace("\n", _ESCAPED_LINE_BREAK)
    return expected


def collections_equal(actual: Sequence[Any], expected: Sequence[Any], *, ignore_new_ids: bool = False,
                      unordered_text_titles: Sequence[str] = ()) -> bool:
    """Whether two collections hold the same records the same number of times.

    ``unordered_text_titles``: records with one of these titles compare their text as a first line plus the
    remaining lines in any order. ``ignore_new_ids``: an id that no expected record has was assigned by the
    application to a new record and is not compared.
    """
    actual, expected = copy.deepcopy(actual), copy.deepcopy(expected)
    for rows in (actual, expected):
        for row in rows:
            if isinstance(row, dict) and row.get("title") in unordered_text_titles:
                lines = unix_newlines(row["text"]).split("\n")
                row["text"] = [lines[0], sorted(lines[1:])]
    if ignore_new_ids:
        known = {row.get("id") for row in expected if isinstance(row, dict) and "id" in row}
        for row in actual:
            if isinstance(row, dict) and row.get("id") not in known:
                row.pop("id", None)
    for rows in (actual, expected):
        for row in rows:
            if isinstance(row, dict):
                for field in UNORDERED_FIELDS:
                    if field in row:
                        row[field] = sorted(row[field], key=canonical_json)
    return bag(actual) == bag(expected)


def matches_expected(actual: Any, expected: Sequence[Any], initial_rows: Sequence[Any],
                     changes: Sequence[Mapping[str, Any]], collection: str, tiers: DeclaredTiers, *,
                     ignore_new_ids: bool = False, unordered_text_titles: Sequence[str] = ()) -> bool:
    """Whether the final collection is the expected one, reading the requested texts within their tiers.

    For every change to ``collection`` the one record it produced is located (a new record by not having
    been there before, an existing one by its id or its address) and each requested field that matches
    within its tier is read as the requested text. The collections must then be equal.
    """
    if not isinstance(actual, list):
        return False
    result = copy.deepcopy(actual)
    known_ids = {row.get("id") for row in initial_rows if isinstance(row, dict) and row.get("id") is not None}
    new_group_names = {change["add"]["name"] for change in changes
                       if change["collection"] == GROUPS and "add" in change and "name" in change["add"]}
    for change in changes:
        if change["collection"] != collection:
            continue
        is_new = "add" in change
        target = change["add"] if is_new else change.get("set", {})
        card_changes = change.get("card_changes", {})
        if not isinstance(target, dict) or not (target or card_changes):
            continue
        original: Mapping[str, Any] = {}
        if is_new:
            candidates = [row for row in result if isinstance(row, dict)
                          and (row.get("id") not in known_ids if row.get("id") is not None
                               else row not in initial_rows)]
            identity = next((field for field in IDENTITY_FIELDS if field in target), None)
            if identity:
                wanted = target[identity]
                candidates = [row for row in candidates
                              if (tiers.name_equal(wanted, row.get(identity)) if tiers.is_name(wanted)
                                  else row.get(identity) == wanted)]
        else:
            originals = [row for row in initial_rows
                         if isinstance(row, dict) and addresses(row, change.get("key"), change.get("value"))]
            if len(originals) != 1:
                return False
            original = originals[0]
            candidates = [row for row in result if isinstance(row, dict)
                          and (row.get("id") == original.get("id") if original.get("id") is not None
                               else addresses(row, change.get("key"), change.get("value")))]
        if len(candidates) != 1:
            return False
        row = candidates[0]
        _read_fields_within_tier(row, target, original, new_group_names, tiers)
        _read_card_within_tier(row, card_changes, original, tiers)
    return collections_equal(result, expected, ignore_new_ids=ignore_new_ids,
                             unordered_text_titles=unordered_text_titles)


def _line_breaks(card_value: str) -> str:
    """A card value with its escaped line breaks as line breaks."""
    return card_value.replace(_ESCAPED_LINE_BREAK, "\n")


def _read_fields_within_tier(row: dict, target: Mapping[str, Any], original: Mapping[str, Any],
                             new_group_names: set, tiers: DeclaredTiers) -> None:
    for field, wanted in target.items():
        found = row.get(field)
        if found == wanted:
            continue
        if (field in IDENTITY_FIELDS and tiers.is_name(wanted) and isinstance(found, str)
                and tiers.name_equal(wanted, found)):
            row[field] = wanted
        elif (field == "folder" and wanted in new_group_names and tiers.is_name(wanted)
              and tiers.name_equal(wanted, found)):
            row[field] = wanted
        elif field == "text" and tiers.lines_equal(found, wanted, original.get("text", "")):
            row[field] = wanted


def _read_card_within_tier(row: dict, card_changes: Mapping[str, str], original: Mapping[str, Any],
                           tiers: DeclaredTiers) -> None:
    for name, wanted in card_changes.items():
        if name not in _TIERED_CARD_PROPERTIES:
            continue
        entries = [entry for entry in row.get("card", []) if property_name(entry) == name]
        if len(entries) != 1 or not isinstance(entries[0][2], str):
            continue
        found = entries[0][2]
        if name == "ORG":
            # A trailing ";" separates the organisation from an empty department and must be kept.
            if (tiers.is_name(wanted.rstrip(";")) and found.endswith(";") == wanted.endswith(";")
                    and tiers.name_equal(wanted.rstrip(";"), found.rstrip(";"))):
                entries[0][2] = wanted
        else:
            notes = [entry for entry in original.get("card", []) if property_name(entry) == "NOTE"]
            prior = _line_breaks(notes[0][2]) if len(notes) == 1 else ""
            if tiers.lines_equal(_line_breaks(found), _line_breaks(wanted), prior):
                entries[0][2] = wanted.replace("\n", _ESCAPED_LINE_BREAK)
