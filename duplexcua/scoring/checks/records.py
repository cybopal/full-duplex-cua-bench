"""Checks on the record collections of an application (notes, lists, alarms, contacts, ...).

See ``record_changes`` for how a task declares its goal and ``sections`` for the optional text normalisations.
Conditions registered here (for ``evidence.conditions``), all about the declared ``initial`` records
(``{collection: [record or value]}``) and ``changes``:

``initial_records``           every declared collection is a list holding each declared record exactly once:
                              a mapping is found by its title, label or name and must have the declared
                              fields (other fields are free; a ``card`` may differ by serialisation defaults),
                              a plain value must occur once. With ``app_assigned_ids`` the declared
                              ``members`` are compared as ids.
``new_records_absent``        nothing a change adds is there yet (a mapping by its title, label or name)
``labelled_records``          for each collection of ``collections``: a list in which each declared record is
                              found exactly once by its ``label`` (a plain value by equality) and equals the
                              declaration
``labelled_records_absent``   nothing a change adds is there yet, by ``label`` or by equality
``initial_values``            each key of ``initial_values`` has the value declared in ``initial``
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .contacts_cards import without_serialisation_defaults
from .declared_tiers import DeclaredTiers
from .evidence import condition, condition_checks
from .record_changes import (IDENTITY_FIELDS, collections_equal, expected_collections, ids_by_name,
                             matches_expected, with_member_ids)
from .registry import Check, check, register
from .sections import Collected, collected_records, initial_state

CHECK_PREFIX, CHECK_SUFFIX = "full_", "_and_non_targets"
# Collections in which a declared list of texts may come back in any order (see ``unordered_text_titles``).
_UNORDERED_TEXT_COLLECTION = "items"


def _identity_field(row: Mapping[str, Any]) -> str:
    return next(field for field in IDENTITY_FIELDS if field in row)


def _field_matches(field: str, found: Mapping[str, Any], wanted: Any) -> bool:
    if found.get(field) == wanted:
        return True
    return field == "card" and (without_serialisation_defaults(found.get(field, []))
                                == without_serialisation_defaults(wanted))


@condition("initial_records")
def _has_initial_records(side: Collected, params: Mapping[str, Any]) -> bool:
    for collection, declared in params["initial"].items():
        rows = side.data.get(collection)
        if not isinstance(rows, list):
            return False
        ids = ids_by_name(side.data) if params.get("app_assigned_ids") else {}
        for row in declared:
            wanted = with_member_ids(row, ids) if isinstance(row, dict) else row
            if isinstance(wanted, dict):
                field = _identity_field(wanted)
                hits = [found for found in rows if found.get(field) == wanted[field]]
                if len(hits) != 1 or not all(_field_matches(k, hits[0], v) for k, v in wanted.items()):
                    return False
            elif rows.count(wanted) != 1:
                return False
    return True


@condition("new_records_absent")
def _new_records_are_absent(side: Collected, params: Mapping[str, Any]) -> bool:
    for change in params["changes"]:
        if "add" not in change:
            continue
        added, rows = change["add"], side.data.get(change["collection"], [])
        if isinstance(added, dict):
            field = _identity_field(added)
            if any(row.get(field) == added[field] for row in rows):
                return False
        elif added in rows:
            return False
    return True


def _same_label(declared: Any, found: Any) -> bool:
    if isinstance(declared, dict) and isinstance(found, dict):
        return found.get("label") == declared["label"]
    return found == declared


@condition("labelled_records")
def _has_labelled_records(side: Collected, params: Mapping[str, Any]) -> bool:
    for collection in params["collections"]:
        rows = side.data.get(collection)
        if not isinstance(rows, list):
            return False
        for declared in params["initial"][collection]:
            hits = [found for found in rows if _same_label(declared, found)]
            if len(hits) != 1 or not collections_equal(hits, [declared]):
                return False
    return True


@condition("labelled_records_absent")
def _labelled_records_are_absent(side: Collected, params: Mapping[str, Any]) -> bool:
    return not any(_same_label(change["add"], found)
                   for change in params["changes"] if "add" in change
                   for found in side.data.get(change["collection"], []))


@condition("initial_values")
def _has_initial_values(side: Collected, params: Mapping[str, Any]) -> bool:
    return all(side.data.get(key) == params["initial"][key] for key in params["initial_values"])


@register("records.evidence")
def evidence(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``evidence.conditions`` for a section read as records: one check per entry of ``checks``.

    The record texts of the final and of the initial state must be readable under the normalisations the
    parameters ask for; if they are not, this raises before any check is yielded.
    """
    side = collected_records(state, params)
    collected_records(initial_state(state), params)
    yield from condition_checks(state, params, side)


@register("records.after_changes")
def after_changes(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``full_<collection>_and_non_targets`` per collection of ``collections``: the final collection is the
    initial one with the declared ``changes`` applied, and nothing else.

    Parameters: ``section``, ``collections``, ``changes``, ``text_tiers``; optionally
    ``collections_required`` (true: every listed collection must exist in the initial state and be a list
    in the final one; otherwise a collection that neither the initial state nor a change has is skipped and
    a collection that is not a list is compared as a value), ``app_assigned_ids`` (ids of new records are
    not compared), ``unordered_text_titles`` and the normalisations of ``sections``.
    Raises when a change cannot be applied to the initial state.
    """
    final = collected_records(state, params).data
    initial = collected_records(initial_state(state), params).data
    tiers = DeclaredTiers(params)
    changes = params["changes"]
    expected = expected_collections(initial, changes)
    required = bool(params.get("collections_required"))

    def options(collection: str) -> dict[str, Any]:
        unordered = params.get("unordered_text_titles", []) if collection == _UNORDERED_TEXT_COLLECTION else ()
        return {"ignore_new_ids": bool(params.get("app_assigned_ids")), "unordered_text_titles": unordered}

    for collection in params["collections"]:
        if not required and collection not in initial and collection not in expected:
            continue
        if required:
            ok = isinstance(final.get(collection), list) and matches_expected(
                final[collection], expected[collection], initial.get(collection, []), changes, collection, tiers,
                **options(collection))
        elif isinstance(expected[collection], list):
            ok = matches_expected(final.get(collection, []), expected[collection], initial.get(collection, []),
                                  changes, collection, tiers, **options(collection))
        else:
            ok = final.get(collection) == expected[collection]
        yield check(CHECK_PREFIX + collection + CHECK_SUFFIX, ok)


@register("records.value_preserved")
def value_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """One check named ``name``: the section's value under ``key`` is what it was initially.

    Parameters: ``section``, ``key``, ``name``. Raises when the initial state has no such value.
    """
    final = collected_records(state, params).data
    initial = collected_records(initial_state(state), params).data
    yield check(params["name"], final.get(params["key"]) == initial[params["key"]])
