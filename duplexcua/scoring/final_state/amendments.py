"""Item-specific amendments of a base task's checks.

An item that shares a base task with other items but changes part of its goal (a second reminder, another output
file) keeps the task's checks and amends some of them. The dataset lists, per item (``item_checks`` of
``scoring/final_state.json``)::

    {"known": [check name], "amend": [{"fn", "params", "names", "replaces"?, "fail_on_error"?}]}

``known``          names the card may select or exclude although the task's own checks did not emit them
``fn``, ``params`` a registered check function and its parameters (``checks.registry``)
``names``          the checks this amendment contributes; others the function yields are dropped
``replaces``       the check they stand in for; without it each stands in for the check of its own name
``fail_on_error``  when the function raises, every check of ``names`` fails; otherwise the exception propagates

A replaced check is replaced in place, at every occurrence; what replaces a check that is not in the list is
appended, in the order of the amendments.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..checks.registry import Check, CheckRunner, UnknownCheck, check, outcome


def _contributed(runner: CheckRunner, app: str, state: Mapping[str, Any], amendment: Mapping[str, Any],
                 reply: str) -> list[Check]:
    names = amendment["names"]
    entry = {"fn": amendment["fn"], "params": amendment.get("params", {})}
    try:
        checks = runner.run(app, state, [entry], reply)["checks"]
    except UnknownCheck:
        raise
    except Exception as error:   # noqa: BLE001 - the amendment declares how an unreadable state is reported
        if not amendment.get("fail_on_error"):
            raise
        return [check(name, False, repr(error)) for name in names]
    return [c for c in checks if c["name"] in names]


def amended(runner: CheckRunner, app: str, state: Mapping[str, Any], result: Mapping[str, Any],
            amendments: Sequence[Mapping[str, Any]], reply: str) -> dict[str, Any]:
    """The result (``{"passed", "checks"}``) with the amendments of one item applied."""
    replacements: dict[str, list[Check]] = {}
    for amendment in amendments:
        checks = _contributed(runner, app, state, amendment, reply)
        if "replaces" in amendment:
            replacements[amendment["replaces"]] = checks
        else:
            replacements.update({c["name"]: [c] for c in checks})
    present = {c["name"] for c in result["checks"]}
    merged = [new for old in result["checks"] for new in replacements.get(old["name"], [old])]
    for name, checks in replacements.items():
        if name not in present:
            merged.extend(checks)
    return outcome(merged)
