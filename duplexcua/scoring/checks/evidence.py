"""Checks about the evidence itself: was the state collected, and did the trial start where the task assumes.

A *condition* is a named yes/no question about one collected state (final or initial) and the check
parameters. Modules register conditions with ``@condition(name)``; this module holds the ones every
application shares:

``collected``                   the collection succeeded, reported no error and the section is complete
``collected_with_error_list``   the same, and the error list is present (and empty)
``running``                     the application was running with at least one window
``committed``                   no edit was left uncommitted in the user interface
``file_receipts``               the section lists files and every file's content matches its digest
``file_receipts_strict``        the same; in addition every path is absolute, every entry well formed, and
                                undecodable content is a failed receipt rather than an unreadable state
``fixtures``                    every file of ``hashes`` (``{path: sha256}``) is there with that digest
``output_absent``               the file ``output`` does not exist
``outputs_absent``              no file of ``expected_files`` exists unless ``hashes`` lists it
``owned_inventory``             the paths under ``owned_roots`` are exactly ``initial_paths``

``evidence.collection_failed`` and ``evidence.uncommitted`` add a failed check when the collection itself
reports a problem; they emit nothing otherwise and are meant to close a specification (``after_error``).

``evidence.conditions`` turns a list of conditions into checks. The condition ``initial_valid`` stands for
the initial state: it holds when every condition of ``initial_conditions`` holds on the state collected before
the trial. An initial state that cannot be read is not valid; it is never an error.
"""
from __future__ import annotations

import hashlib
from typing import Any, Callable, Iterator, Mapping

from .plain_text import file_bytes
from .registry import Check, UnknownCheck, check, register
from .sections import Collected, collected, collected_records, initial_state

Condition = Callable[[Collected, Mapping[str, Any]], bool]
INITIAL_VALID = "initial_valid"
_LINK_TYPES = ("dir", "symlink")

_CONDITIONS: dict[str, Condition] = {}


def condition(name: str) -> Callable[[Condition], Condition]:
    """Register a condition under ``name``."""
    def decorator(function: Condition) -> Condition:
        if name in _CONDITIONS and _CONDITIONS[name] is not function:
            raise ValueError(f"condition {name!r} is registered twice")
        _CONDITIONS[name] = function
        return function
    return decorator


def registered_condition(name: str) -> Condition:
    """The condition registered under ``name``."""
    try:
        return _CONDITIONS[name]
    except KeyError:
        raise UnknownCheck(f"condition {name!r} is not registered") from None


@condition("collected")
def _is_collected(side: Collected, params: Mapping[str, Any]) -> bool:
    return (side.state.get("collect_ok") is True and not side.state.get("collect_errors")
            and side.data.get("complete") is True)


@condition("collected_with_error_list")
def _is_collected_with_error_list(side: Collected, params: Mapping[str, Any]) -> bool:
    return (side.state.get("collect_ok") is True and side.state.get("collect_errors") == []
            and side.data.get("complete") is True)


@condition("running")
def _is_running(side: Collected, params: Mapping[str, Any]) -> bool:
    return side.data.get("running") is True and bool(side.data.get("windows"))


@condition("committed")
def _is_committed(side: Collected, params: Mapping[str, Any]) -> bool:
    return not side.data.get("terminal_unavailable")


@condition("file_receipts")
def _has_file_receipts(side: Collected, params: Mapping[str, Any]) -> bool:
    files = side.data.get("files")
    if not isinstance(files, dict) or not files:
        return False
    for entry in files.values():
        if entry.get("type") == "file":
            if hashlib.sha256(file_bytes(entry)).hexdigest() != entry.get("sha256"):
                return False
        elif entry.get("type") not in _LINK_TYPES:
            return False
    return True


@condition("file_receipts_strict")
def _has_strict_file_receipts(side: Collected, params: Mapping[str, Any]) -> bool:
    files = side.data.get("files")
    if not isinstance(files, dict) or not files:
        return False
    for path, entry in files.items():
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(entry, dict):
            return False
        if entry.get("type") == "file":
            try:
                raw = file_bytes(entry)
            except Exception:   # noqa: BLE001 - content that cannot be decoded is a failed receipt
                return False
            if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
                return False
        elif entry.get("type") not in _LINK_TYPES:
            return False
    return True


@condition("fixtures")
def _has_fixtures(side: Collected, params: Mapping[str, Any]) -> bool:
    files = side.data.get("files", {})
    return all(files.get(path, {}).get("sha256") == digest for path, digest in params["hashes"].items())


@condition("output_absent")
def _output_is_absent(side: Collected, params: Mapping[str, Any]) -> bool:
    return params["output"] not in side.data.get("files", {})


@condition("outputs_absent")
def _outputs_are_absent(side: Collected, params: Mapping[str, Any]) -> bool:
    files = side.data["files"]
    return all(path not in files for path in set(params["expected_files"]) - set(params["hashes"]))


@condition("owned_inventory")
def _owned_inventory_is_initial(side: Collected, params: Mapping[str, Any]) -> bool:
    owned = {path for path in side.data["files"]
             if any(path == root or path.startswith(root + "/") for root in params["owned_roots"])}
    return owned == set(params["initial_paths"])


def initial_valid(state: Mapping[str, Any], params: Mapping[str, Any]) -> bool:
    """Whether the state collected before the trial meets every condition of ``initial_conditions``."""
    conditions = [registered_condition(name) for name in params["initial_conditions"]]
    try:
        before = collected_records(initial_state(state), params)
        return all([holds(before, params) for holds in conditions])
    except Exception:   # noqa: BLE001 - an initial state that cannot be read is not a valid one
        return False


def condition_checks(state: Mapping[str, Any], params: Mapping[str, Any], side: Collected) -> list[Check]:
    """The checks of ``params["checks"]`` on ``side``; all of them or, when one cannot be read, an error."""
    checks = []
    for entry in params["checks"]:
        name = entry["condition"]
        holds = initial_valid(state, params) if name == INITIAL_VALID else registered_condition(name)(side, params)
        checks.append(check(entry["name"], holds))
    return checks


@register("evidence.conditions")
def conditions(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check per entry of ``checks`` (``[{"name", "condition"}]``), in that order, on the final state.

    Parameters: ``section``; ``checks``; ``initial_conditions`` when a check uses ``initial_valid``; whatever
    the named conditions read. Raises when the section of the final state cannot be read, before any check
    is yielded.
    """
    yield from condition_checks(state, params, collected(state, params))


@register("evidence.requires")
def requires(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> tuple[Check, ...]:
    """No check: raises unless the section of the final and of the initial state both hold every key of
    ``keys``. Placed before entries that cannot say anything without that evidence."""
    for side in (collected(state, params), collected(initial_state(state), params)):
        for key in params["keys"]:
            side.data[key]
    return ()


@register("evidence.collection_failed")
def collection_failed(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``collection_complete``, failed, when the collection failed or reported errors; nothing otherwise."""
    if state.get("collect_ok") is False or state.get("collect_errors"):
        yield check("collection_complete", False, state.get("collect_errors", []))


@register("evidence.uncommitted")
def uncommitted(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``terminal_committed``, failed, when the section reports an edit left uncommitted in the user
    interface; nothing otherwise. Parameters: ``section``."""
    if (state.get(params["section"]) or {}).get("terminal_unavailable"):
        yield check("terminal_committed", False)
