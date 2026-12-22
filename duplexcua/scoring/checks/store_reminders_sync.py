"""Derived and replication fields of a reminder record that the application rewrites when a reminder is edited.

A collected reminder carries ``extra``: the columns of its database row that are not part of the reminder as a
user sees it. Three of them follow an edit: the display date (derived from the due date), the time of the last
banner, and the resolution token map, a JSON document ``{"map": {property: {"counter", "modificationTime",
...}}, ...}`` wrapped as ``{"blob": <base64>}`` that counts the edits of each property.
"""
from __future__ import annotations

import base64
import json
import math
from datetime import datetime, timezone
from typing import Any, Mapping

DISPLAY_DATE = "ZDISPLAYDATEDATE"
LAST_BANNER = "ZLASTBANNERPRESENTATIONDATE"
TOKEN_MAP = "ZRESOLUTIONTOKENMAP_V3_JSONDATA"
_DERIVED = (DISPLAY_DATE, LAST_BANNER, TOKEN_MAP)
# Seconds between the Unix epoch and the reference date of the store's timestamps (2001-01-01).
_REFERENCE_DATE_OFFSET = 978307200
_TIME_OF_DAY = ("hour", "minute", "second")
# Token map property -> the reminder field whose edit advances it.
_EDITABLE_PROPERTIES = (("titleDocument", "title"), ("dueDate", "due"), ("priority", "priority"))
_ALWAYS_WITH_AN_EDIT = "lastModifiedDate"
_BLOB = "blob"
_MAP = "map"
_COUNTER, _MODIFIED = "counter", "modificationTime"


def _without(mapping: Mapping[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in mapping.items() if key not in keys}


def _is_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _decoded(wrapper: Any) -> Any:
    if not isinstance(wrapper, dict) or set(wrapper) != {_BLOB}:
        raise ValueError("invalid resolution map wrapper")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate resolution map key")
            result[key] = value
        return result
    return json.loads(base64.b64decode(wrapper[_BLOB], validate=True), object_pairs_hook=unique)


def _token_maps_consistent(current: Mapping[str, Any], previous: Mapping[str, Any],
                           reminder: Mapping[str, Any], original: Mapping[str, Any]) -> bool:
    try:
        now, before = _decoded(current[TOKEN_MAP]), _decoded(previous[TOKEN_MAP])
        if (not isinstance(now, dict) or not isinstance(before, dict) or set(now) != set(before)
                or _without(now, _MAP) != _without(before, _MAP)):
            return False
        now, before = now[_MAP], before[_MAP]
        if not isinstance(now, dict) or not isinstance(before, dict) or set(now) != set(before):
            return False
        allowed = {name for name, field in _EDITABLE_PROPERTIES if reminder.get(field) != original.get(field)}
        if allowed:
            allowed.add(_ALWAYS_WITH_AN_EDIT)
        for name in now:
            token, old_token = now[name], before[name]
            if token == old_token:
                continue
            if name not in allowed or not isinstance(token, dict) or not isinstance(old_token, dict):
                return False
            if (set(token) != set(old_token)
                    or _without(token, _COUNTER, _MODIFIED) != _without(old_token, _COUNTER, _MODIFIED)):
                return False
            if (type(token.get(_COUNTER)) is not int or type(old_token.get(_COUNTER)) is not int
                    or old_token[_COUNTER] < 0 or token[_COUNTER] <= old_token[_COUNTER]):
                return False
            if (not _is_number(token.get(_MODIFIED)) or not _is_number(old_token.get(_MODIFIED))
                    or token[_MODIFIED] < old_token[_MODIFIED]):
                return False
        return True
    except (ValueError, TypeError, KeyError):
        return False


def derived_fields_consistent(current: Any, previous: Any, reminder: Mapping[str, Any],
                              original: Mapping[str, Any]) -> bool:
    """Whether the ``extra`` columns of an edited reminder (``current``) follow from the ones it had
    (``previous``) and from the edit that turned ``original`` into ``reminder``.

    Every other column is unchanged; the display date is midnight UTC of the reminder's date-only due date;
    the banner time did not go back; in the token map only the properties of the edited fields (title, due
    date, priority) and the modification date advanced, each with a higher counter and a time that is not
    earlier. Raises when the display date is present and the due date lacks a calendar date.
    """
    if not isinstance(current, dict) or not isinstance(previous, dict):
        return False
    if set(current) != set(previous) or _without(current, *_DERIVED) != _without(previous, *_DERIVED):
        return False
    if DISPLAY_DATE in current:
        due = reminder.get("due") or {}
        if any(due.get(part) is not None for part in _TIME_OF_DAY):
            return False
        midnight = datetime(due["year"], due["month"], due["day"], tzinfo=timezone.utc).timestamp()
        expected = midnight - _REFERENCE_DATE_OFFSET
        if not _is_number(current[DISPLAY_DATE]) or current[DISPLAY_DATE] != expected:
            return False
    if current.get(LAST_BANNER) != previous.get(LAST_BANNER):
        shown, shown_before = current[LAST_BANNER], previous[LAST_BANNER]
        if (not _is_number(shown) or shown < 0
                or (shown_before is not None and (not _is_number(shown_before) or shown < shown_before))):
            return False
    if current.get(TOKEN_MAP) == previous.get(TOKEN_MAP):
        return True
    return _token_maps_consistent(current, previous, reminder, original)
