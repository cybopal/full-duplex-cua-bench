"""Checks on a reminder store: lists and reminders before and after a trial.

The section holds ``native``: ``{"complete", "calendars": [{"id", "name", "source_type", "writable", ...}],
"items": [{"id", "calendar", "title", "notes", "due", "start", "completed", "priority", "alarms", "url",
"recurrence", "extra"?, ...}]}``; ``calendars`` are the reminder lists, an item's ``calendar`` is the id of its
list, ``due`` is ``{"year", "month", "day", "hour", "minute", "second"}`` or nothing.

Expected texts (list names, titles, notes) are compared in the tier the task declares for them in
``text_tiers`` (``declared_tiers``); the notes of a reminder that existed before are compared verbatim.
Every function returns all of its checks or, when the store cannot be read, raises before the first one.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ...matching.text_tiers import MACOS_RULES, match
from .declared_tiers import EXACT, DeclaredTiers
from .native_rows import keyed
from .registry import Check, check, register
from .reminders_store import strictly_equal
from .sections import collected, initial_state
from .store_reminders_sync import derived_fields_consistent

_LOCAL_SOURCE = 0
_LINE_BREAKS = "\r\n"
# A reminder with nothing but its title.
_BARE_FIELDS = {"completed": False, "due": None, "start": None, "alarms": [], "notes": "", "priority": 0, "url": None,
                "recurrence": False}
# What an edit of title, due date and priority may change in a reminder; notes are compared apart.
_EDITED_FIELDS = ("title", "due", "priority", "alarms", "extra", "notes")


def _by_id(rows: Any) -> dict[Any, Any]:
    return {row["id"]: row for row in rows}


def _without(mapping: Mapping[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in mapping.items() if key not in keys}


def _same(tiers: DeclaredTiers, expected: str, actual: Any) -> bool:
    tier = tiers.tier(expected)
    return expected == actual if tier == EXACT else match(tier, expected, actual, rules=MACOS_RULES)


@dataclass(frozen=True)
class _Store:
    """Both collections by id, after (``items``, ``lists``) and before the trial."""

    items: dict[Any, Any]
    items_before: dict[Any, Any]
    lists: dict[Any, Any]
    lists_before: dict[Any, Any]

    @property
    def new_items(self) -> list[Any]:
        return [row for ident, row in self.items.items() if ident not in self.items_before]

    @property
    def new_lists(self) -> list[Any]:
        return [row for ident, row in self.lists.items() if ident not in self.lists_before]

    def preserved(self, edited: Any = None) -> list[Check]:
        """The two checks on what was there before; the reminder with the id ``edited`` may differ."""
        return [check("existing_items_preserved",
                      all(ident in self.items and self.items[ident] == row
                          for ident, row in self.items_before.items() if ident != edited)),
                check("existing_calendars_preserved",
                      all(self.lists.get(ident) == row for ident, row in self.lists_before.items()))]


def _opened(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Check, _Store | None]:
    """``native_complete`` and, when it holds, the store."""
    library = collected(state, params).data.get("native") or {}
    before = collected(initial_state(state), params).data.get("native") or {}
    complete = check("native_complete", library.get("complete") is True and before.get("complete") is True)
    if not complete["ok"]:
        return complete, None
    return complete, _Store(_by_id(library["items"]), _by_id(before["items"]),
                            _by_id(library["calendars"]), _by_id(before["calendars"]))


def _is_bare(row: Mapping[str, Any]) -> bool:
    """Whether a reminder has nothing but its title: open, undated, no alarm, note, priority, link, repeat."""
    return (row.get("completed") is False and row.get("due") is None and row.get("start") is None
            and row.get("alarms") == [] and row.get("notes") == "" and row.get("priority") == 0
            and row.get("url") is None and row.get("recurrence") is False)


@register("store_reminders.list_created")
def list_created(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """A new list with new, bare reminders.

    ``native_complete``                the store was read completely before and after; alone when it fails
    ``existing_items_preserved``       every initial reminder is unchanged
    ``existing_calendars_preserved``   every initial list is unchanged
    ``<list_check>``                   exactly one list is new; it is named ``list_name``, local and writable
    ``one_new_reminder``               as many reminders are new as ``titles`` has entries
    ``<reminders_check>``              each title of ``titles`` names exactly one new reminder, and every new
                                       reminder is in the new list and has nothing but its title

    Parameters: ``section``, ``list_name``, ``titles``, ``text_tiers``, ``list_check``, ``reminders_check``.
    """
    complete, store = _opened(state, params)
    if store is None:
        return [complete]
    tiers = DeclaredTiers(params)
    checks = [complete, *store.preserved()]
    new_lists, new_items, titles = store.new_lists, store.new_items, params["titles"]
    checks.append(check(params["list_check"],
                        len(new_lists) == 1 and _same(tiers, params["list_name"], new_lists[0]["name"])
                        and new_lists[0]["source_type"] == _LOCAL_SOURCE and new_lists[0]["writable"] is True))
    checks.append(check("one_new_reminder", len(new_items) == len(titles)))
    target = new_lists[0]["id"] if len(new_lists) == 1 else None
    checks.append(check(params["reminders_check"],
                        len(new_items) == len(titles)
                        and all(sum(_same(tiers, title, row.get("title")) for row in new_items) == 1
                                for title in titles)
                        and all(row.get("calendar") == target and _is_bare(row) for row in new_items)))
    return checks


@register("store_reminders.reminder_saved")
def reminder_saved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """One reminder with a title, notes and a due date in the existing list ``list_name``: a new one, or,
    with ``edited``, the initial reminder titled ``edited["from_title"]`` after an edit.

    ``native_complete``                the store was read completely before and after; alone when it fails
    ``existing_items_preserved``       every initial reminder but the edited one is unchanged
    ``existing_calendars_preserved``   every initial list is unchanged
    ``no_extra_calendars``             the lists are the initial ones
    ``reminder_identity_count``        exactly one reminder is new; none when a reminder is edited
    ``reminder_title_notes_due``       the reminder is in the list, open, due on ``due``, titled ``title``
                                       (``edited["title"]`` after an edit) and its notes are ``notes`` but for
                                       final line breaks
    ``new_reminder_defaults``          a new reminder has no priority, start, link or repeat, and a list of alarms
    ``<edited["check"]>``              instead, after an edit: the priority is one of ``edited["priorities"]``
                                       and nothing changed but title, due date, priority and what the store
                                       derives from them (``store_reminders_sync``)

    When no initial reminder has the title ``edited["from_title"]``, the reminder is looked for as a new one.
    Parameters: ``section``, ``list_name``, ``title``, ``notes``, ``due``, ``text_tiers``, ``edited?``
    (``{"from_title", "title", "priorities", "check"}``). Raises when the list does not exist initially.
    """
    complete, store = _opened(state, params)
    if store is None:
        return [complete]
    tiers, edited = DeclaredTiers(params), params.get("edited")
    original_id = None
    if edited is not None:
        original_id = next((row["id"] for row in store.items_before.values()
                            if row["title"] == edited["from_title"]), None)
    checks = [complete, *store.preserved(original_id)]
    new_items = store.new_items
    checks.append(check("no_extra_calendars", not store.new_lists and set(store.lists) == set(store.lists_before)))
    if original_id:
        row, added, title = store.items.get(original_id, {}), 0, edited["title"]
    else:
        row, added, title = (new_items[0] if len(new_items) == 1 else {}), 1, params["title"]
    checks.append(check("reminder_identity_count",
                        len(new_items) == added and len(store.items) == len(store.items_before) + added))
    target = next(entry["id"] for entry in store.lists_before.values() if entry["name"] == params["list_name"])
    due = row.get("due") or {}
    checks.append(check("reminder_title_notes_due",
                        _same(tiers, title, row.get("title")) and row.get("calendar") == target
                        and _notes_match(tiers, params["notes"], row, verbatim=bool(original_id))
                        and due == params["due"] and row.get("completed") is False))
    if original_id:
        original = store.items_before[original_id]
        checks.append(check(edited["check"],
                            row.get("priority") in edited["priorities"]
                            and _without(row, *_EDITED_FIELDS) == _without(original, *_EDITED_FIELDS)
                            and row.get("notes", "").rstrip(_LINE_BREAKS)
                            == original.get("notes", "").rstrip(_LINE_BREAKS)
                            and ("extra" in row) == ("extra" in original)
                            and derived_fields_consistent(row.get("extra", {}), original.get("extra", {}),
                                                          row, original)))
    else:
        checks.append(check("new_reminder_defaults",
                            row.get("priority") == 0 and row.get("start") is None
                            and isinstance(row.get("alarms"), list) and row.get("url") is None
                            and row.get("recurrence") is False))
    return checks


def _notes_match(tiers: DeclaredTiers, expected: str, row: Mapping[str, Any], *, verbatim: bool) -> bool:
    notes = row.get("notes", "").rstrip(_LINE_BREAKS)
    return notes == expected if verbatim else _same(tiers, expected, notes)


@dataclass(frozen=True)
class _StrictStore:
    """Reminders and lists by id, after and before the trial, every row with an id of its own."""

    items: dict[str, dict[str, Any]]
    items_before: dict[str, dict[str, Any]]
    lists: dict[str, dict[str, Any]]
    lists_before: dict[str, dict[str, Any]]

    @property
    def added(self) -> list[dict[str, Any]]:
        return [row for ident, row in self.items.items() if ident not in self.items_before]


def _strictly_opened(state: Mapping[str, Any], params: Mapping[str, Any]) -> _StrictStore:
    """The store; raises unless it was read completely before and after the trial."""
    before, library = state["initial"][params["section"]]["native"], state[params["section"]]["native"]
    if library["complete"] is not True or before["complete"] is not True:
        raise ValueError("the store was not read completely")
    return _StrictStore(keyed(library["items"]), keyed(before["items"]),
                        keyed(library["calendars"]), keyed(before["calendars"]))


@register("store_reminders.reminder_added")
def reminder_added(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """``reminder_title_notes_due``: exactly one reminder is new; it is open, in the only initial list named
    ``list_name``, due on ``due``, titled ``title``, and its notes are ``notes`` but for final line breaks; no
    reminder is titled ``absent_title``.

    Parameters: ``section``, ``list_name``, ``title``, ``notes``, ``due``, ``absent_title``, ``text_tiers``.
    Raises when the store or the new reminder cannot be read.
    """
    store, tiers = _strictly_opened(state, params), DeclaredTiers(params)
    targets = [ident for ident, row in store.lists_before.items() if row["name"] == params["list_name"]]
    ok = len(store.added) == 1 and len(targets) == 1
    if ok:
        row = store.added[0]
        ok = (row["calendar"] == targets[0] and _same(tiers, params["title"], row["title"])
              and _same(tiers, params["notes"], row["notes"].rstrip(_LINE_BREAKS))
              and strictly_equal(row["due"], params["due"]) and row["completed"] is False
              and all(other["title"] != params["absent_title"] for other in store.items.values()))
    return [check("reminder_title_notes_due", ok)]


@register("store_reminders.bare_reminders_added")
def bare_reminders_added(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """Reminders with nothing but a title were added to a new list.

    ``<count_check>``       as many reminders are new as ``titles`` has entries and no other is gone
    ``<reminders_check>``   exactly one new list is named ``list_name``; each title names exactly one of the new
                            reminders, and all of them are in that list with nothing set but the title

    Parameters: ``section``, ``list_name``, ``titles``, ``text_tiers``, ``count_check``, ``reminders_check``.
    Raises when the store or a new reminder cannot be read.
    """
    store, tiers, titles = _strictly_opened(state, params), DeclaredTiers(params), params["titles"]
    added = store.added
    targets = [ident for ident, row in store.lists.items()
               if ident not in store.lists_before and row["name"] == params["list_name"]]
    placed = (len(targets) == 1 and len(added) == len(titles)
              and all(sum(_same(tiers, title, row["title"]) for row in added) == 1 for title in titles)
              and all(row["calendar"] == targets[0]
                      and all(strictly_equal(row[field], value) for field, value in _BARE_FIELDS.items())
                      for row in added))
    return [check(params["count_check"],
                  len(added) == len(titles) and len(store.items) == len(store.items_before) + len(titles)),
            check(params["reminders_check"], placed)]
