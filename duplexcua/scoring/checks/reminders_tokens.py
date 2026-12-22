"""What may change in a reminder's database row when the application edits one of its fields.

Besides the visible fields, a row (``extra`` of a reminder, see ``reminders_store``) carries a *resolution
token map*: ``{"blob": base64 of a JSON document {"map": {field: token}, ...}}`` with one token
``{"counter", "modificationTime", "replicaID"}`` per field the application has written. Editing a field
advances that field's token (a higher counter, a time that does not go back, the same replica) and the token
of the modification date; completing a reminder may also add the token of the completion date. The date the
reminder's banner was last shown may move forward at any time. Every other column must stay as it was.
"""
from __future__ import annotations

import base64
import json
import uuid
from typing import Any, Mapping

from .reminders_store import COMPLETED_COLUMN, COMPLETION_COLUMN, UNREADABLE, is_number, require, strictly_equal

TOKEN_MAP_COLUMN = "ZRESOLUTIONTOKENMAP_V3_JSONDATA"
BANNER_COLUMN = "ZLASTBANNERPRESENTATIONDATE"
_TOKEN_FIELDS = {"counter", "modificationTime", "replicaID"}
_MAP = "map"
_COMPLETION_TOKEN = "completionDate"
_COMPLETING_TOKENS = frozenset({"completed", "lastModifiedDate", _COMPLETION_TOKEN})
_NOTES_TOKENS = frozenset({"notesDocument", "lastModifiedDate"})


def _without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        require(key not in out, "duplicate JSON key")
        out[key] = value
    return out


def _reject_constant(name: str) -> None:
    raise ValueError("nonfinite JSON")


def decoded_token_map(value: Any) -> dict[str, Any]:
    """The JSON document of a token map column; raises unless it is a well-formed ``{"blob"}`` whose document
    is an object with an object ``map``, without duplicate keys or non-finite numbers."""
    require(type(value) is dict and set(value) == {"blob"} and type(value["blob"]) is str, "map blob shape")
    document = json.loads(base64.b64decode(value["blob"], validate=True),
                          object_pairs_hook=_without_duplicate_keys, parse_constant=_reject_constant)
    require(type(document) is dict and type(document[_MAP]) is dict, "map document shape")
    return document


def token_valid(token: Any, new: bool = False) -> bool:
    """Whether ``token`` is a well-formed token; a ``new`` one has a positive counter and a time that is not
    negative. The replica is a hyphenated UUID, all lower or all upper case."""
    if type(token) is not dict or set(token) != _TOKEN_FIELDS:
        return False
    if type(token["counter"]) is not int or token["counter"] < (1 if new else 0):
        return False
    if not is_number(token["modificationTime"]) or (new and token["modificationTime"] < 0):
        return False
    try:
        replica = token["replicaID"]
        return type(replica) is str and replica in (str(uuid.UUID(replica)), str(uuid.UUID(replica)).upper())
    except (ValueError, AttributeError):
        return False


def token_map_advanced(previous: Any, current: Any, completing: bool) -> bool:
    """Whether ``current`` is ``previous`` or differs from it only by the token advances of one edit: of
    completing the reminder when ``completing``, else of editing its notes."""
    if strictly_equal(previous, current):
        return True
    try:
        before, after = decoded_token_map(previous), decoded_token_map(current)
        require(before.keys() == after.keys()
                and strictly_equal({k: v for k, v in before.items() if k != _MAP},
                                   {k: v for k, v in after.items() if k != _MAP}), "map envelope changed")
        old_tokens, tokens = before[_MAP], after[_MAP]
        allowed = _COMPLETING_TOKENS if completing else _NOTES_TOKENS
        addable = {_COMPLETION_TOKEN} if completing else set()
        require(set(old_tokens) <= set(tokens) <= set(old_tokens) | addable, "map keys changed")
        for key, token in tokens.items():
            if key not in old_tokens:
                require(key == _COMPLETION_TOKEN and completing and token_valid(token, new=True), "new token")
            elif not strictly_equal(old_tokens[key], token):
                old = old_tokens[key]
                require(key in allowed and token_valid(old) and token_valid(token), "unauthorized map change")
                require(token["counter"] > old["counter"] and token["modificationTime"] >= old["modificationTime"]
                        and token["replicaID"] == old["replicaID"], "map counter/time/replica")
        return True
    except UNREADABLE:
        return False


def _banner_moved_forward(before: Any, after: Any) -> bool:
    return bool(is_number(after) and after >= 0 and (before is None or is_number(before) and after >= before >= 0))


def row_preserved(before: Mapping[str, Any], after: Mapping[str, Any], *, completing: bool,
                  completed_at: Any = None) -> bool:
    """Whether the row ``after`` has the columns of ``before`` with nothing changed but what one edit changes.

    ``completing`` selects the token advances that are allowed (see ``token_map_advanced``). With
    ``completed_at`` the completion columns must say "completed at that time" instead of being unchanged.
    """
    if before.keys() != after.keys():
        return False
    for key in before:
        if completed_at is not None and key in (COMPLETED_COLUMN, COMPLETION_COLUMN):
            if not strictly_equal(after[key], 1 if key == COMPLETED_COLUMN else completed_at):
                return False
        elif key == BANNER_COLUMN and not strictly_equal(before[key], after[key]):
            if not _banner_moved_forward(before[key], after[key]):
                return False
        elif key == TOKEN_MAP_COLUMN:
            if not token_map_advanced(before[key], after[key], completing):
                return False
        elif not strictly_equal(before[key], after[key]):
            return False
    return True
