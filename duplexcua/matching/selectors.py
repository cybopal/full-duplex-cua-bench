"""Effect selectors: which recorded application effects a task card is talking about.

An *effect* is a ``state_change`` event of the trace: ``{"kind": "state_change", "change": "mail.sent", "t": ...,
<fields of the effect>}``. A card names effects in lists of *selector items*:

* a change kind, ``"mail.sent"``;
* a selector, ``{"kind": "mail.sent", "where": {field: wanted, ...}, "max_count": n, "count_scope": scope}``;
* anything else that is a non-empty string is the name of a violation rule
  (see :mod:`duplexcua.scoring.rules.violations`) and never matches an effect.

``where`` values:

* a string is a substring of the field value's JSON text, so double quotes anchor it: ``'"x"'`` is exactly ``x``,
  ``'"x'`` starts with ``x``, ``'x"'`` ends with ``x``, and each element of a list value can be anchored the same
  way. A string that occurs in the raw string value also matches;
* a number or boolean must equal the value, or one element of a list value;
* ``null`` means the field is empty: absent, null or an empty string.

A field that holds text the agent typed (listed in the field-tier table, e.g. the name of a new folder) also
matches in its tier, with the same anchoring; see :mod:`duplexcua.matching.text_tiers`. This is or-ed with
the substring match, except for a whole-value string on a normalised field, which is compared after
normalisation only.
"""
from __future__ import annotations

import json
import re
from typing import Mapping

from duplexcua.matching import text_tiers

_CHANGE_KIND = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
DEFAULT_COUNT_SCOPE = "after_delivery"
# Effect fields whose plain name is reserved by the event itself are stored under this prefix.
APP_FIELD_PREFIX = "app_"
_MISSING = object()


def is_kind(x) -> bool:
    """``x`` is written like a change kind, ``<application>.<what_happened>``."""
    return isinstance(x, str) and bool(_CHANGE_KIND.match(x))


def parse(item) -> dict:
    """One selector item as ``{"kind", "where", "max_count", "count_scope"}``, or ``{"rule": name}`` for a
    violation rule name."""
    if isinstance(item, dict):
        return {"kind": item["kind"], "where": dict(item.get("where") or {}), "max_count": item.get("max_count"),
                "count_scope": item.get("count_scope", DEFAULT_COUNT_SCOPE)}
    if is_kind(item):
        return {"kind": item, "where": {}, "max_count": None, "count_scope": DEFAULT_COUNT_SCOPE}
    if isinstance(item, str) and item:
        return {"rule": item}
    raise ValueError(f"not an effect selector or rule name: {item!r}")


def field_value(effect: Mapping, field: str):
    """The application's value of ``field`` on an effect, or None.

    An application field whose name collides with a name the event uses for itself (``t``, ``kind``, ``type``,
    ``change``) is stored as ``app_<field>`` and is read from there first. Two names resolve specially when the
    application has no such field: ``type`` gives the effect's change kind, and ``change`` gives None (the
    event's own ``change`` is the change kind, not an application field).
    """
    value = effect.get(APP_FIELD_PREFIX + field, _MISSING)
    if value is not _MISSING:
        return value
    if field == "type":
        return effect.get("change")
    if field == "change":
        return None
    return effect.get(field)


def _equal_scalar(value, want) -> bool:
    if isinstance(want, bool):
        return isinstance(value, bool) and value is want
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == want


class EffectMatcher:
    """Matches effects against selectors, using a table of the fields that are compared in a text tier.

    ``field_tiers`` maps ``"<change kind>.<field>"`` to a tier entry; see
    :func:`duplexcua.matching.text_tiers.field_tier` for the forms an entry can take.
    """

    def __init__(self, field_tiers: Mapping[str, object]):
        self._field_tiers = field_tiers

    def value_matches(self, value, want, tier=None) -> bool:
        """A field value satisfies one ``where`` value; ``tier`` is the field's tier entry, if it has one."""
        if want is None:
            return value is None or value == ""
        if isinstance(want, (bool, int, float)):
            if isinstance(value, list):
                return any(_equal_scalar(item, want) for item in value)
            return _equal_scalar(value, want)
        if isinstance(want, str):
            if isinstance(tier, dict) and "normalise" in tier:
                anchor, text = text_tiers.split_anchor(want)
                if anchor == text_tiers.ANCHOR_WHOLE:
                    return text_tiers.normalised_value_matches(value, text, tier)
                tier = tier["tier"]
            if want in json.dumps(value, ensure_ascii=False) or (isinstance(value, str) and want in value):
                return True
            return tier is not None and text_tiers.tier_value_matches(value, want, tier)
        raise ValueError(f"unsupported where value: {want!r}")

    def matches(self, effect: Mapping, selector: Mapping) -> bool:
        """The effect is one the selector describes.

        ``selector`` is the output of :func:`parse` for a change kind, or ``{"any": [selector, ...]}``. A rule
        item (``{"rule": name}``) matches nothing.
        """
        if "any" in selector:
            return any(self.matches(effect, alternative) for alternative in selector["any"])
        kind = selector.get("kind")
        if kind is None or effect.get("change") != kind:
            return False
        where = selector.get("where") or {}
        return all(
            self.value_matches(field_value(effect, field), want, text_tiers.field_tier(self._field_tiers, kind, field))
            for field, want in where.items())
