"""Three-valued predicates over a collected state.

A card names its final expectations as predicates: expressions that are ``True``, ``False`` or ``None``
(unknown: the state does not hold the evidence) on a state. An expression is one of::

    {"all": [expr, ...]}      False if any is False, else None if any is None, else True
    {"any": [expr, ...]}      True if any is True, else None if any is None, else False
    {"not": expr}
    {"path": [key, ...], "op": <operator>, "value": <operand>}

``path`` walks dict keys and list indexes from the state. A value that was read as ``null`` on the way is a
failed read (unknown); a key that is absent makes every operator but ``exists`` unknown. Operators:

``exists``          the path is present (``value`` true) or absent (``value`` false); an absent path counts only
                    on a complete state
``eq``              equal to the operand (numbers compare by value, booleans are not numbers)
``eq_path``         equal to the value at a second path (the operand)
``eq_path_append``  a string equal to the string at the second path followed by ``suffix``
``tree_equal``      two file trees with the same names and, per entry, the same type, content digest, tags, lock
                    flag and file identity
``set_equal``       a list of strings with the same members as the operand
``keys_equal``      a dict with exactly the operand's keys (extra keys fail at once; missing ones only on a
                    complete state)
``contains``        a string containing the operand (whitespace- and escape-normalised) or a list containing an
                    equal element; a miss counts only on a complete state
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable, Mapping

_ABSENT = object()
OPERATORS = ("exists", "eq", "eq_path", "eq_path_append", "tree_equal", "set_equal", "keys_equal", "contains")
_SECOND_PATH_OPERATORS = ("eq_path", "eq_path_append", "tree_equal")
_TREE_FIELDS = ("type", "sha256", "tags", "locked", "ino", "dev")
_TREE_REQUIRED = {"type", "tags", "locked"}
_TREE_REQUIRED_FILE = {"sha256", "ino", "dev"}


def all3(values: Iterable[bool | None]) -> bool | None:
    values = list(values)
    return False if False in values else None if None in values else True


def any3(values: Iterable[bool | None]) -> bool | None:
    values = list(values)
    return True if True in values else None if None in values else False


def equal(a: Any, b: Any) -> bool:
    """Deep equality in which ``True`` is not ``1`` but ``1`` is ``1.0``."""
    if type(a) is not type(b):
        return type(a) in (int, float) and type(b) in (int, float) and a == b
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    return a == b


def normalized_text(value: str) -> str:
    """NFC text with single spaces; escaped quotes and doubled backslashes of a serialised label undone."""
    value = re.sub(r'\\+"', '"', value)
    value = value.replace("\\\\", "\\")
    return " ".join(unicodedata.normalize("NFC", value).split())


def _step(value: Any, key: Any) -> Any:
    if isinstance(value, dict) and isinstance(key, str):
        return value.get(key, _ABSENT)
    if isinstance(value, list) and type(key) is int and key < len(value):
        return value[key]
    return _ABSENT


def _tree_equal(value: Any, other: Any, complete: bool) -> bool | None:
    if not isinstance(value, dict) or not isinstance(other, dict):
        return None
    for tree in (value, other):
        for info in tree.values():
            required = set(_TREE_REQUIRED)
            if isinstance(info, dict) and info.get("type") == "file":
                required |= _TREE_REQUIRED_FILE
            if not isinstance(info, dict) or not required <= info.keys() or any(info[k] is None for k in required):
                return None

    def projected(tree: Mapping[str, Mapping[str, Any]]) -> dict:
        return {name: {k: sorted(info.get(k, [])) if k == "tags" else info.get(k) for k in _TREE_FIELDS}
                for name, info in tree.items()}
    return equal(projected(value), projected(other)) if complete else None


def _against_second_path(expr: Mapping[str, Any], value: Any, state: Mapping[str, Any], complete: bool) -> bool | None:
    other: Any = state
    for key in expr["value"]:
        other = _step(other, key)
        if other is _ABSENT:
            return None
    if other is None or value is None:
        return None
    if expr["op"] == "eq_path_append":
        if not isinstance(value, str) or not isinstance(other, str):
            return None
        return equal(value, other + expr["suffix"])
    if expr["op"] == "tree_equal":
        return _tree_equal(value, other, complete)
    return equal(value, other)


def predicate(expr: Mapping[str, Any], state: Any, complete: bool = False) -> bool | None:
    """Value of ``expr`` on ``state``; ``complete`` says the state is a full collection, so absence is proof."""
    if not isinstance(state, dict):
        return None
    if "all" in expr:
        return all3(predicate(x, state, complete) for x in expr["all"])
    if "any" in expr:
        return any3(predicate(x, state, complete) for x in expr["any"])
    if "not" in expr:
        inner = predicate(expr["not"], state, complete)
        return None if inner is None else not inner
    op, want = expr["op"], expr["value"]
    if op not in OPERATORS:
        raise ValueError(f"unknown predicate operator {op!r}")
    value: Any = state
    for key in expr["path"]:
        if value is None:
            return None
        value = _step(value, key)
        if value is _ABSENT:
            break
    if op == "exists":
        if value is _ABSENT and not complete:
            return None
        return (value is not _ABSENT) == want
    if value is _ABSENT:
        return None
    if op in _SECOND_PATH_OPERATORS:
        return _against_second_path(expr, value, state, complete)
    if op == "set_equal":
        return isinstance(value, list) and all(isinstance(x, str) for x in value) and set(value) == set(want)
    if op == "eq":
        return equal(value, want)
    if op == "keys_equal":
        if not isinstance(value, dict) or set(value) - set(want):
            return False
        return set(value) == set(want) if complete else None
    if isinstance(value, str) and isinstance(want, str):
        hit = normalized_text(want) in normalized_text(value)
    elif isinstance(value, list):
        hit = any(equal(x, want) for x in value)
    else:
        return False
    return True if hit else False if complete else None


def leaves(expr: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    """The path expressions of a predicate, in order."""
    for combinator in ("all", "any"):
        if combinator in expr:
            for part in expr[combinator]:
                yield from leaves(part)
            return
    if "not" in expr:
        yield from leaves(expr["not"])
    else:
        yield expr
