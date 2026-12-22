"""Text comparisons of the final-state checks, each recorded so that it can be evaluated again later.

A check compares text the agent typed (a message, a name, a note) with the text the task expects. How strictly
depends on the comparison: every one has a *check id* ``"<app>.<check function>.<parameter>"``, and the tier table
of the dataset (``env/web/check_tiers.json``) gives its tier (see :mod:`duplexcua.matching.text_tiers`) and,
for the ``exact`` tier, two optional flags: ``case_insensitive`` and ``raw`` (verbatim, whitespace included).

:func:`check` makes one comparison, adds its ``PASS`` / ``FAIL`` line to the result and stores a record

    {"check_id", "tier", "mode", "expected", "actual", "candidates", "also", "detail", "ok",
     "case_insensitive"?, "raw"?, "count"?, "allow"?}

in the result's ``content`` list; :func:`evaluate` computes ``ok`` from such a record alone. The modes:

``eq``               ``actual`` equals ``expected`` in the tier
``contains``         ``expected`` occurs in ``actual``
``one``              exactly ``count`` (default one) of ``candidates`` equal ``expected``
``any``              at least one of ``candidates`` equals ``expected``
``list``             ``actual`` and ``expected`` are lists of equal length, equal element by element
``prefix``           ``actual`` starts with ``expected``
``prefix_contains``  ``expected`` is ``[prefix, added]``: ``actual`` starts with the prefix and ``added`` occurs
                     after it
``forbid``           ``expected`` is a text that must be absent from ``actual`` (or from every candidate)

The tier table is read on first use, never at import.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Mapping

from duplexcua.envs.web.data import env_data
from duplexcua.matching.text_tiers import (
    codes,
    match_at,
    name_equal,
    segments,
    text_contains,
    text_starts_with,
    tokens,
)
from duplexcua.matching.text_tiers import match as _tier_match

TIERS_FILE = "check_tiers.json"


class Result:
    """Outcome of one check function: its ``PASS`` / ``FAIL`` lines, the verdict and the comparison records."""

    def __init__(self) -> None:
        self.passed = True
        self.details: list[str] = []
        self.content: list[dict[str, Any]] = []

    def check(self, ok: Any, message: str) -> bool:
        """Add one line; the result passes only while every line does."""
        ok = bool(ok)
        self.details.append(("PASS " if ok else "FAIL ") + message)
        self.passed = self.passed and ok
        return ok

    def out(self) -> dict[str, Any]:
        """The result as the dict a check function returns (``content`` only when there are records)."""
        out: dict[str, Any] = {"passed": self.passed, "details": self.details}
        if self.content:
            out["content"] = self.content
        return out


# ------------------------------------------------------------------ a value inside running text

_ASCII_FORMS = {0xFF10 + digit: ord("0") + digit for digit in range(10)}  # full-width digits
_ASCII_FORMS[0xFF1A] = ord(":")
_ASCII_FORMS.update({0x2019: ord("'"), 0x2018: ord("'"), 0x201C: ord('"'), 0x201D: ord('"')})
_CJK = "[\u3400-\u4dbf\u4e00-\u9fff]"
_SPACES_AFTER_DIGIT = re.compile(rf"(?<=\d) +(?={_CJK})")
_SPACES_BEFORE_DIGIT = re.compile(rf"(?<={_CJK}) +(?=\d)")
# Chinese numerals, and the characters that can continue a spoken number or time (dian "point / o'clock", ban "half").
_CJK_NUMERALS = set(
    "\u96f6\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341\u767e\u5343\u4e07\u4e24\u5e7a\u3007")
_CJK_NUMBER_EDGE = _CJK_NUMERALS | set("\u70b9\u534a")
_CJK_HOUR_MARKS = "\u70b9\u65f6"                        # dian, shi: "o'clock"
_CJK_HOUR_FRACTIONS = ("\u534a", "\u4e00\u523b", "\u4e09\u523b")  # half past, a quarter past, three quarters past
_CJK_MONEY_UNITS = set("\u5757\u5143\u5200")           # kuai, yuan, dao: a smaller unit may follow
_CJK_SMALL_MONEY_UNITS = "\u6bdb\u89d2"                # mao, jiao


def _plain(text: str) -> str:
    """Lower case with full-width digits, colon and curly quotes as ASCII, and no space between a digit and a CJK
    character."""
    text = text.translate(_ASCII_FORMS).lower()
    return _SPACES_BEFORE_DIGIT.sub("", _SPACES_AFTER_DIGIT.sub("", text))


def _starts_on_boundary(text: str, start: int, value: str) -> bool:
    if start == 0:
        return True
    before = text[start - 1]
    if value[0].isdigit():
        if before.isdigit():
            return False
        if before in ".:" and start >= 2 and text[start - 2].isdigit():  # "1.15" and "1:15" do not contain "15"
            return False
    if value[0] in _CJK_NUMERALS and before in _CJK_NUMBER_EDGE:
        return False
    if value[0].isascii() and value[0].isalpha() and (before.isascii() and before.isalpha() or before == "-"):
        return False  # "twenty-four" does not contain "four"
    return True


def _ends_on_boundary(text: str, end: int, value: str) -> bool:
    rest = text[end:]
    if not rest:
        return True
    after = rest[0]
    if value[-1].isdigit():
        if after.isdigit():
            return False
        if after in ".:" and len(rest) > 1 and rest[1].isdigit():  # "15.50" and "10:30" do not contain "15", "10"
            return False
    if value[-1] in _CJK_NUMERALS and after in _CJK_NUMBER_EDGE:
        return False
    if value[-1] in _CJK_HOUR_MARKS and (rest.startswith(_CJK_HOUR_FRACTIONS) or after.isdigit()
                                         or after in _CJK_NUMERALS):
        return False  # ten o'clock is not in half past ten
    if value[-1] in _CJK_MONEY_UNITS and (after.isdigit() or after in _CJK_NUMERALS
                                          or after in _CJK_SMALL_MONEY_UNITS):
        return False
    if value[-1].isascii() and value[-1].isalpha() and after.isascii() and after.isalpha():  # "week" in "weeks"
        return False
    return True


def contains_value(text: str, value: str) -> bool:
    """``value`` occurs in ``text`` (case ignored) and is not part of a longer number or ASCII word."""
    text, value = _plain(text), _plain(value)
    if not value:
        return False
    start = text.find(value)
    while start >= 0:
        if _starts_on_boundary(text, start, value) and _ends_on_boundary(text, start + len(value), value):
            return True
        start = text.find(value, start + 1)
    return False


# ------------------------------------------------------------------ comparisons in a tier

def _single_spaced(text: str | None) -> str:
    return " ".join((text or "").split())


def exact_eq(expected: Any, actual: Any, case_insensitive: bool = False, raw: bool = False) -> bool:
    """Exact tier: equal once runs of whitespace are single spaces; ``raw`` compares verbatim instead."""
    if actual is None or expected is None:
        return False
    if raw:
        return str(expected) == str(actual)
    e, a = _single_spaced(str(expected)), _single_spaced(str(actual))
    return e.casefold() == a.casefold() if case_insensitive else e == a


def contains(hay: str | None, needle: str | None) -> bool:
    """``needle`` occurs in ``hay`` on token boundaries; False when either is None."""
    return hay is not None and needle is not None and text_contains(hay, needle)


def prefix_then_contains(hay: str, prefix: str, needle: str) -> bool:
    """``hay`` starts with the tokens of ``prefix`` and ``needle`` occurs after them."""
    known = codes(prefix) | codes(needle)
    have = tokens(hay, known_codes=known)
    wanted_prefix = segments(tokens(prefix, known_codes=codes(hay)))
    wanted = segments(tokens(needle, known_codes=codes(hay)))
    after = match_at(have, 0, wanted_prefix) if wanted_prefix else None
    return (after is not None and bool(wanted)
            and any(match_at(have, k, wanted) is not None for k in range(after, len(have))))


def forbid_hit(text: str | None, value: str | None) -> bool:
    """A text that must be absent occurs in ``text``: on token boundaries, or literally outside a longer number
    or word."""
    if text is None or value is None:
        return False
    return text_contains(text, value) or contains_value(text, value)


def match(tier: str, expected: Any, actual: Any, case_insensitive: bool = False, raw: bool = False) -> bool:
    """One comparison in a tier (``contains``: ``expected`` occurs in ``actual``). The flags apply to the exact
    tier only."""
    if tier == "exact":
        return exact_eq(expected, actual, case_insensitive, raw)
    return _tier_match(tier, expected, actual)


def forbidden(tier: str, value: str, actual: Any, case_insensitive: bool = False, allow: str | None = None) -> bool:
    """A text that must be absent is present in ``actual`` (one text or a list of texts).

    Exact tier: an item equals it. Name tier: an item equals it as a name or once whitespace is single-spaced.
    Text and contains tiers: it occurs in an item (:func:`forbid_hit`). ``allow`` is the text that is required
    instead: outside the exact tier an item that equals ``allow`` is never a hit, even when the required text
    contains the forbidden one.
    """
    items = actual if isinstance(actual, list) else [actual]
    for item in items:
        if item is None:
            continue
        if allow is not None and tier != "exact" and match(tier, allow, item, case_insensitive):
            continue
        if tier == "exact" and exact_eq(value, item, case_insensitive):
            return True
        if tier == "name" and (name_equal(value, item) or _single_spaced(value) == _single_spaced(item)):
            return True
        if tier in ("text", "contains") and forbid_hit(item, value):
            return True
    return False


def evaluate(record: Mapping[str, Any], tier: str | None = None) -> bool:
    """The verdict of a comparison record, in ``tier`` (default: the tier stored in the record)."""
    tier = tier or record["tier"]
    ci = record.get("case_insensitive", False)
    if record.get("raw"):
        return bool(record.get("also", True)) and exact_eq(record["expected"], record.get("actual"), raw=True)
    mode, e, a, candidates = record["mode"], record["expected"], record.get("actual"), record.get("candidates")
    if mode == "eq":
        ok = match(tier, e, a, ci)
    elif mode == "contains":
        if tier in ("text", "contains", "name"):
            ok = contains(a, e)
        elif ci:
            ok = a is not None and _single_spaced(e).casefold() in _single_spaced(a).casefold()
        else:
            ok = a is not None and _single_spaced(e) in _single_spaced(a)
    elif mode == "one":
        ok = sum(match(tier, e, c, ci) for c in candidates or []) == record.get("count", 1)
    elif mode == "any":
        ok = any(match(tier, e, c, ci) for c in candidates or [])
    elif mode == "list":
        ok = a is not None and len(a) == len(e) and all(match(tier, x, y, ci) for x, y in zip(e, a))
    elif mode == "prefix":
        ok = a is not None and (text_starts_with(a, e) if tier in ("text", "name")
                                else _single_spaced(a).startswith(_single_spaced(e)))
    elif mode == "prefix_contains":
        if a is None:
            ok = False
        elif tier in ("text", "name", "contains"):
            ok = prefix_then_contains(a, *e)
        else:
            prefix, added, text = _single_spaced(e[0]), _single_spaced(e[1]), _single_spaced(a)
            ok = text.startswith(prefix) and added in text[len(prefix):]
    elif mode == "forbid":
        ok = not forbidden(tier, e, candidates if candidates is not None else a, ci, record.get("allow"))
    else:
        raise ValueError(f"unknown mode {mode!r}")
    return bool(record.get("also", True)) and bool(ok)


# ------------------------------------------------------------------ comparisons by check id

def tier_of(check_id: str) -> Mapping[str, Any]:
    """The tier table entry of a check id: ``{"tier": ..., "case_insensitive"?: True, "raw"?: True}``."""
    entry = env_data(TIERS_FILE).get(check_id)
    if entry is None:
        raise KeyError(f"content check {check_id!r} has no tier in {TIERS_FILE}")
    return entry


def check(r: Any, check_id: str, expected: Any, actual: Any, message: str, also: Any = True,
          candidates: list | None = None, mode: str = "eq", count: int = 1, located: Any = None,
          allow: str | None = None) -> bool:
    """Make the comparison ``check_id`` and add its line and its record to the result ``r``; returns the verdict.

    ``also``: the other conditions of the same line (counts, recipients); ``located`` (mode ``one``): the matched
    candidate, stored as ``actual``; ``allow`` (mode ``forbid``): see :func:`forbidden`.
    """
    info = tier_of(check_id)
    record = {"check_id": check_id, "tier": info["tier"], "mode": mode, "expected": expected,
              "actual": located if mode == "one" and located is not None else actual,
              "candidates": candidates, "also": bool(also), "detail": len(r.details)}
    for flag in ("case_insensitive", "raw"):
        if info.get(flag):
            record[flag] = True
    if mode == "one" and count != 1:
        record["count"] = count
    if mode == "forbid" and allow is not None:
        record["allow"] = allow
    record["ok"] = evaluate(record)
    r.content.append(record)
    r.check(record["ok"], message)
    return record["ok"]


def matches(check_id: str, expected: Any, actual: Any) -> bool:
    """``actual`` equals ``expected`` in the tier of ``check_id``."""
    info = tier_of(check_id)
    return match(info["tier"], expected, actual, info.get("case_insensitive", False), info.get("raw", False))


def locate(check_id: str, expected: Any, candidates: Iterable, key: Callable[[Any], Any] = lambda x: x) -> list:
    """The candidates whose ``key`` equals ``expected`` in the tier of ``check_id``."""
    return [c for c in candidates if matches(check_id, expected, key(c))]


def is_forbidden(check_id: str, value: str, actual: Any) -> bool:
    """The text ``value``, which must be absent, is present in ``actual`` (see :func:`forbidden`)."""
    info = tier_of(check_id)
    return forbidden(info["tier"], value, actual, info.get("case_insensitive", False))
