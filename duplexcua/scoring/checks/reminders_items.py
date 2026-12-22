"""Checks of what a trial did to the reminders of a store: which were kept, deleted, added or edited.

Reminders are followed by id from the store collected before the trial (``reminders_store.inventory``), found
there by title. Every function takes ``section`` and raises when the store of either state cannot be read or
a title it is asked about did not exist before the trial.

Expected titles and notes are compared in the tier the task declares for them in ``text_tiers`` (see
``declared_tiers``), verbatim when it declares none.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, match
from .declared_tiers import DeclaredTiers
from .registry import Check, UnknownCheck, check, register
from .reminders_store import (COMPLETED_COLUMN, COMPLETION_COLUMN, ITEM_FIELDS, Store, is_number, require,
                              stores, strictly_equal)
from .reminders_tokens import TOKEN_MAP_COLUMN, row_preserved

# A reminder created with nothing but its title.
NEW_ITEM_FIELDS = {"notes": "", "due": None, "start": None, "priority": 0, "completed": False, "completion": None,
                   "url": None, "alarms": [], "recurrence": False}
NEW_ITEM_COLUMNS = {"ZFLAGGED": 0, "ZPARENTREMINDER": None, COMPLETED_COLUMN: 0, COMPLETION_COLUMN: None}
COMPLETED, NOTES = "completed", "notes"
# The fields an edit of each kind may change.
_EDITED_FIELDS = {COMPLETED: frozenset({"completed", "completion", "extra"}), NOTES: frozenset({"notes", "extra"})}


def _ids_by_title(store: Store) -> dict[str, str]:
    return {item["title"]: item["id"] for item in store.items.values()}


def _target_pair(before: Store, after: Store, title: str, columns_kept: bool = False) -> tuple[dict, dict]:
    """The one initial reminder titled ``title`` and what it is now; raises when several had the title, when it
    is gone and, with ``columns_kept``, when its row lost a column or had no token map."""
    found = [item for item in before.items.values() if item["title"] == title]
    require(len(found) == 1, "unique original target")
    old, new = found[0], after.items[found[0]["id"]]
    if columns_kept:
        require(old["extra"].keys() <= new["extra"].keys() and TOKEN_MAP_COLUMN in old["extra"], "row columns")
    return old, new


def _same_text(tiers: DeclaredTiers, expected: str, actual: str) -> bool:
    return match(tiers.tier(expected), expected, actual, rules=MACOS_RULES, raw=True)


@register("reminders.others_preserved")
def others_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``all_originals_preserved``: every initial reminder but the ones titled ``targets`` is still there,
    unchanged in every field and column.

    Parameters: ``section``, ``targets`` (titles, may be empty).
    """
    before, after = stores(state, params)
    ids = _ids_by_title(before)
    target_ids = {ids[title] for title in params["targets"]}
    yield check("all_originals_preserved",
                all(key in after.items and strictly_equal(item, after.items[key])
                    for key, item in before.items.items() if key not in target_ids))


@register("reminders.item_deleted")
def item_deleted(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``exact_one_deleted``: the reminders are the initial ones without the one titled ``title``;
    ``deleted_title_absent``: no reminder has that title.

    Parameters: ``section``, ``title``.
    """
    before, after = stores(state, params)
    title = params["title"]
    deleted = _ids_by_title(before)[title]
    yield check("exact_one_deleted", set(after.items) == set(before.items) - {deleted})
    yield check("deleted_title_absent", not any(item["title"] == title for item in after.items.values()))


def _is_new_item(item: Mapping[str, Any], wanted: list[Mapping[str, str]], list_ids: Mapping[str, str],
                 tiers: DeclaredTiers) -> bool:
    matches = [want for want in wanted if _same_text(tiers, want["title"], item["title"])]
    return (set(item) == ITEM_FIELDS and len(matches) == 1
            and item["calendar"] == list_ids.get(matches[0]["list"])
            and all(strictly_equal(item[field], value) for field, value in NEW_ITEM_FIELDS.items())
            and all(column in item["extra"] and strictly_equal(item["extra"][column], value)
                    for column, value in NEW_ITEM_COLUMNS.items()))


@register("reminders.items_added")
def items_added(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Four checks that exactly the reminders of ``added`` (``[{"title", "list"}]``) were created.

    ``<count_check>``: the initial reminders are all there and as many new ones as declared;
    ``no_duplicates``: each declared title is the title of exactly one reminder;
    ``new_fields_exact``: every new reminder has one declared title, lies in that title's list (a list that
    existed before the trial) and has nothing set but its title;
    ``correct_list_counts``: every initial list grew by the number of reminders declared for it. This last
    check raises when a declared list did not exist before the trial.

    Parameters: ``section``, ``added``, ``count_check``, ``text_tiers`` (the tier of each title).
    """
    before, after = stores(state, params)
    wanted, tiers = params["added"], DeclaredTiers(params)
    old, new = before.items, after.items
    added = set(new) - set(old)
    yield check(params["count_check"],
                set(old) <= set(new) and len(added) == len(wanted) and len(new) == len(old) + len(wanted))
    yield check("no_duplicates",
                all(sum(_same_text(tiers, want["title"], item["title"]) for item in new.values()) == 1
                    for want in wanted))
    list_ids = {c["name"]: c["id"] for c in before.lists.values()}
    as_declared = [_is_new_item(new[key], wanted, list_ids, tiers) for key in added]
    yield check("new_fields_exact", len(added) == len(wanted) and all(as_declared))
    yield check("correct_list_counts", all(
        sum(item["calendar"] == list_id for item in new.values())
        == sum(item["calendar"] == list_id for item in old.values())
        + sum(list_ids[want["list"]] == list_id for want in wanted) for list_id in before.lists))


@register("reminders.targets_kept")
def targets_kept(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``same_item_inventory``: no reminder was added or removed; ``unique_original_targets``: each title of
    ``targets`` is the title of exactly one reminder.

    Parameters: ``section``, ``targets`` (titles).
    """
    before, after = stores(state, params)
    yield check("same_item_inventory", set(after.items) == set(before.items))
    yield check("unique_original_targets",
                all(sum(item["title"] == title for item in after.items.values()) == 1 for title in params["targets"]))


def _completed(item: Mapping[str, Any]) -> bool:
    return item.get("completed") is True and is_number(item.get("completion")) and item["completion"] > 0


def _notes_are(item: Mapping[str, Any], expected: str, params: Mapping[str, Any]) -> bool:
    notes = item.get("notes")
    return (type(notes) is str and (not params["notes_trimmed"] or notes == notes.strip())
            and _same_text(DeclaredTiers(params), expected, notes))


def _transition_made(kind: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    if kind == COMPLETED:
        return (old["completed"] is False and new["completed"] is True and is_number(new["completion"])
                and new["completion"] > 0)
    return type(new["notes"]) is str and old["notes"] != new["notes"]


def _row_edited(kind: str, old: Mapping[str, Any], new: Mapping[str, Any], params: Mapping[str, Any]) -> bool:
    if params["change_required"] and not _transition_made(kind, old, new):
        return False
    completing = kind == COMPLETED
    return row_preserved(old["extra"], new["extra"], completing=completing,
                         completed_at=new["completion"] if completing else None)


@register("reminders.targets_changed")
def targets_changed(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Per title of ``targets``, the checks of ``target_checks`` (``[{"name", "check"}]``) in that order, each
    named ``<name><title>``, on the reminder that had the title before the trial:

    ``changed``        ``change`` is ``completed``: it is completed, with a completion time; ``notes``: its notes
                       are ``notes[title]`` (without surrounding white space when ``notes_trimmed``)
    ``other_fields``   its other fields are unchanged
    ``row``            ``changed`` holds and its database row changed only as that one edit changes it; with
                       ``change_required`` the edit must be a change (not completed before, other notes before)

    Parameters: ``section``, ``targets``, ``change``, ``target_checks``, ``change_required``; for ``notes``:
    ``notes`` (``{title: text}``), ``notes_trimmed``, ``text_tiers``. A reminder that is gone fails all three.
    With ``strict_targets`` (``{"columns_kept": bool}``) the function raises instead, before any check, when a
    title was not unique, a reminder is gone or, with ``columns_kept``, its row lost a column.
    """
    before, after = stores(state, params)
    kind = params["change"]
    if kind not in _EDITED_FIELDS:
        raise UnknownCheck(f"unknown reminder change {kind!r}")
    if "strict_targets" in params:
        for title in params["targets"]:
            _target_pair(before, after, title, **params["strict_targets"])
    ids = _ids_by_title(before)
    for title in params["targets"]:
        old, new = before.items[ids[title]], after.items.get(ids[title], {})
        changed = _completed(new) if kind == COMPLETED else _notes_are(new, params["notes"][title], params)
        for entry in params["target_checks"]:
            yield check(entry["name"] + title, _target_outcome(entry["check"], kind, old, new, changed, params))


@register("reminders.completed_or_untouched")
def completed_or_untouched(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """``<name>``: the row of the reminder titled ``title`` before the trial changed only as completing it
    changes it, whether the reminder is completed now or was completed and reopened in between.

    Parameters: ``section``, ``title``, ``name``. Raises when the title was not unique or the reminder is gone.
    """
    before, after = stores(state, params)
    old, new = _target_pair(before, after, params["title"])
    if new["completed"]:
        kept = _transition_made(COMPLETED, old, new) and row_preserved(
            old["extra"], new["extra"], completing=True, completed_at=new["completion"])
    else:
        kept = (not old["completed"] and strictly_equal(old["completion"], new["completion"])
                and TOKEN_MAP_COLUMN in old["extra"] and row_preserved(old["extra"], new["extra"], completing=True))
    return [check(params["name"], kept)]


def _target_outcome(name: str, kind: str, old: Mapping[str, Any], new: Mapping[str, Any], changed: bool,
                    params: Mapping[str, Any]) -> bool:
    if name == "changed":
        return changed
    if name == "other_fields":
        return strictly_equal(_without(old, _EDITED_FIELDS[kind]), _without(new, _EDITED_FIELDS[kind]))
    if name == "row":
        return bool(changed and _row_edited(kind, old, new, params))
    raise UnknownCheck(f"unknown reminder target check {name!r}")


def _without(item: Mapping[str, Any], fields: frozenset[str]) -> dict[str, Any]:
    return {k: v for k, v in item.items() if k not in fields}
