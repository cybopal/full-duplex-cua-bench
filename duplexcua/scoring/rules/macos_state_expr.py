"""Expressions over the collected final state of a macOS trial, written as JSON.

An expression is a literal (number, boolean, null, a string not starting with ``$``), a
variable (``"$name"``), or a list ``[operator, argument, ...]``:

  ``["lit", value]``                       any JSON value, unevaluated
  ``["let", "$x", value, body]``           ``body`` with ``$x`` bound
  ``["get", mapping, key, default?]``      ``mapping.get(key, default)``
  ``["item", container, key]``             ``container[key]``
  ``["has", container, key]``              ``key in container``
  ``["in", value, container]``, ``["eq", a, b]``, ``["ne", a, b]``, ``["gt", a, b]``, ``["ge", a, b]``
  ``["is", a, b]``                         identity, for ``true`` / ``false`` / ``null``
  ``["and", a, ...]``, ``["or", a, ...]``, ``["not", a]``   as in Python: ``and`` / ``or`` return an operand
  ``["len", a]``, ``["list", a, ...]``, ``["is_list", a]``
  ``["filter", "$x", items, test]``, ``["map", "$x", items, value]``, ``["chain", lists]``
  ``["any", "$x", items, test]``, ``["all", "$x", items, test]``
  ``["dict", "$x", items, key, value]``, ``["set", items]``, ``["items", mapping]``
  ``["lines", text]``, ``["slice", sequence, start, end]``, ``["lower", text]``, ``["casefold", text]``,
  ``["rstrip", text, chars]``, ``["concat", a, b]``, ``["json", value]``

An expression that cannot be evaluated on the state at hand (a missing key, a value of
another type) raises ``ValueError``: the rule does not apply to such a state.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Mapping

VARIABLE_PREFIX = "$"


def _bind(variables: Mapping[str, Any], name: str, value: Any) -> dict[str, Any]:
    return {**variables, name[len(VARIABLE_PREFIX):]: value}


def _and(args: list, variables: Mapping[str, Any]) -> Any:
    value: Any = True
    for arg in args:
        value = _evaluate(arg, variables)
        if not value:
            return value
    return value


def _or(args: list, variables: Mapping[str, Any]) -> Any:
    value: Any = False
    for arg in args:
        value = _evaluate(arg, variables)
        if value:
            return value
    return value


def _comprehension(build: Callable[[Any, Mapping[str, Any]], Any]):
    def run(args: list, variables: Mapping[str, Any]) -> Any:
        name, items, body = args[0], _evaluate(args[1], variables), args[2:]
        return build(((item, _bind(variables, name, item)) for item in items), body)
    return run


_LAZY: dict[str, Callable[[list, Mapping[str, Any]], Any]] = {
    "lit": lambda args, variables: args[0],
    "let": lambda args, variables: _evaluate(args[2], _bind(variables, args[0], _evaluate(args[1], variables))),
    "and": _and,
    "or": _or,
    "filter": _comprehension(lambda pairs, body: [item for item, scope in pairs if _evaluate(body[0], scope)]),
    "map": _comprehension(lambda pairs, body: [_evaluate(body[0], scope) for _, scope in pairs]),
    "any": _comprehension(lambda pairs, body: any(_evaluate(body[0], scope) for _, scope in pairs)),
    "all": _comprehension(lambda pairs, body: all(_evaluate(body[0], scope) for _, scope in pairs)),
    "dict": _comprehension(lambda pairs, body: {_evaluate(body[0], scope): _evaluate(body[1], scope)
                                                for _, scope in pairs}),
}

_EAGER: dict[str, Callable[..., Any]] = {
    "get": lambda mapping, key, default=None: mapping.get(key, default),
    "item": lambda container, key: container[key],
    "has": lambda container, key: key in container,
    "in": lambda value, container: value in container,
    "eq": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "gt": lambda a, b: a > b,
    "ge": lambda a, b: a >= b,
    "is": lambda a, b: a is b,
    "not": lambda a: not a,
    "len": len,
    "list": lambda *values: list(values),
    "is_list": lambda a: isinstance(a, list),
    "chain": lambda lists: [x for inner in lists for x in inner],
    "set": lambda items: frozenset(items),
    "items": lambda mapping: [[k, v] for k, v in mapping.items()],
    "lines": lambda text: text.splitlines(),
    "slice": lambda sequence, start, end: sequence[start:end],
    "lower": lambda text: text.lower(),
    "casefold": lambda text: text.casefold(),
    "rstrip": lambda text, chars: text.rstrip(chars),
    "concat": lambda a, b: a + b,
    "json": json.dumps,
}


def _evaluate(expr: Any, variables: Mapping[str, Any]) -> Any:
    if isinstance(expr, str):
        return variables[expr[len(VARIABLE_PREFIX):]] if expr.startswith(VARIABLE_PREFIX) else expr
    if not isinstance(expr, list):
        return expr
    operator, args = expr[0], expr[1:]
    if operator in _LAZY:
        return _LAZY[operator](args, variables)
    if operator not in _EAGER:
        raise ValueError(f"unknown state expression operator {operator!r}")
    return _EAGER[operator](*(_evaluate(arg, variables) for arg in args))


def evaluate(expr: Any, variables: Mapping[str, Any]) -> Any:
    """Value of ``expr`` with the given variables (without the ``$``)."""
    try:
        return _evaluate(expr, variables)
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError(f"state expression cannot be evaluated: {type(exc).__name__}: {exc}") from exc
