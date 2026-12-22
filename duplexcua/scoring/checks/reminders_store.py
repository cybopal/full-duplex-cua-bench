"""The reminder store of a collected state: its lists and reminders, read strictly.

A section of a reminders task holds ``native``: ``{"complete", "query", "calendars": [list], "items":
[reminder]}``, read from the application's database with every completed reminder included. A list is
``{"id", "name", "source", "source_type", "writable"}``. A reminder is ``{"id", "calendar" (its list's id),
"title", "notes", "url", "due", "start", "priority", "completed", "completion", "alarms", "recurrence",
"extra"}``; ``extra`` holds the remaining columns of the reminder's database row.

``inventory`` returns both keyed by id, or raises when the state does not hold a complete, well-typed store:
checks built on it never compare half-read evidence. Values are compared with ``strictly_equal``, which keeps
``true``, ``1`` and ``1.0`` apart.

Conditions (``evidence.conditions``):

``reminders_committed``           no edit was left uncommitted in the user interface (no pending dialog)
``reminders_store_as_declared``   the store is what ``initial`` declares, and the workspace holds only its
                                  guard file (``guard_file``, ``guard_sha256``)

``initial`` is ``{"lists": [name], "initial": [{"name", "list"}], "native_fields": {title: {field: value}},
"absent_titles": [title], "workspace": directory}``: the named lists are local and writable and hold exactly
the declared reminders, each found once by its title with the declared field values, and no reminder has one
of the absent titles.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterator, Mapping

from .guest_files import unchanged
from .evidence import condition
from .registry import Check, check, register
from .sections import SECTION, Collected

# What an unreadable store raises; anything else is a programming error.
UNREADABLE = (KeyError, TypeError, ValueError, OverflowError)
ITEM_FIELDS = frozenset({"id", "calendar", "title", "notes", "url", "due", "start", "priority", "completed",
                         "completion", "alarms", "recurrence", "extra"})
COMPLETED_COLUMN, COMPLETION_COLUMN = "ZCOMPLETED", "ZCOMPLETIONDATE"
_FULL_QUERY = "all-including-completed"
_DATE_FIELDS, _TIME_FIELDS = ("year", "month", "day"), ("hour", "minute", "second")
_LOCAL_SOURCE, _LOCAL_SOURCE_TYPE = "local", 0


@dataclass(frozen=True)
class Store:
    """The lists and the reminders of one collected state, each keyed by id."""

    lists: dict[str, dict[str, Any]]
    items: dict[str, dict[str, Any]]


def strictly_equal(a: Any, b: Any) -> bool:
    """Equality of two JSON values that tells booleans, integers, floats and null apart at every depth."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(strictly_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(strictly_equal(x, y) for x, y in zip(a, b))
    return a == b


def is_number(value: Any) -> bool:
    """Whether ``value`` is a finite integer or float (a boolean is not a number)."""
    return type(value) in (int, float) and math.isfinite(value)


def require(holds: Any, message: str) -> None:
    """Raise ``ValueError(message)`` unless ``holds``."""
    if not holds:
        raise ValueError(message)


def committed(section: Any) -> bool:
    """Whether the section reports neither an unavailable user interface nor a pending dialog."""
    return (type(section) is dict and not section.get("terminal_unavailable")
            and section.get("uncommitted_dialogs", []) == [])


def _require_item(item: dict[str, Any], lists: Mapping[str, Any]) -> None:
    require(ITEM_FIELDS <= item.keys(), "missing item fields")
    require(type(item["calendar"]) is str and item["calendar"] in lists, "calendar reference")
    require(type(item["title"]) is str and type(item["notes"]) is str, "text type")
    require(item["url"] is None or type(item["url"]) is str, "URL type")
    require(type(item["priority"]) is int and type(item["completed"]) is bool
            and type(item["recurrence"]) is bool and type(item["alarms"]) is list, "default field types")
    require(item["start"] is None or is_number(item["start"]), "start type")
    require(item["completion"] is None or is_number(item["completion"]), "completion type")
    if item["due"] is not None:
        due = item["due"]
        require(type(due) is dict and set(due) == {*_DATE_FIELDS, *_TIME_FIELDS}, "due fields")
        require(all(type(due[k]) is int for k in _DATE_FIELDS), "due date types")
        require(all(due[k] is None or type(due[k]) is int for k in _TIME_FIELDS), "due time types")
    extra = item["extra"]
    require(type(extra) is dict, "extra type")
    require(type(extra[COMPLETED_COLUMN]) is int and extra[COMPLETED_COLUMN] == int(item["completed"]),
            "completed column mismatch")
    require(strictly_equal(extra[COMPLETION_COLUMN], item["completion"]), "completion column mismatch")


def inventory(state: Mapping[str, Any], section: str) -> Store:
    """The store of ``state[section]``; raises one of ``UNREADABLE`` unless the collection succeeded, the
    application was running with nothing uncommitted, and every list, reminder and file entry is well formed."""
    require(state["collect_ok"] is True and state["collect_errors"] == [], "collection")
    data = state[section]
    require(data["running"] is True and type(data["windows"]) is list and data["windows"], "application")
    require(committed(data), "uncommitted terminal")
    native = data["native"]
    require(native["complete"] is True and native["query"] == _FULL_QUERY, "store inventory")
    keyed = []
    for key in ("calendars", "items"):
        rows = native[key]
        require(type(rows) is list, key + " array")
        require(all(type(row) is dict and type(row["id"]) is str and row["id"] for row in rows), key + " IDs")
        require(len({row["id"] for row in rows}) == len(rows), key + " duplicate IDs")
        keyed.append({row["id"]: row for row in rows})
    lists, items = keyed
    require(all(type(c["name"]) is str and c["name"] and type(c["source"]) is str
                and type(c["source_type"]) is int and type(c["writable"]) is bool for c in lists.values()),
            "list fields")
    require(len({c["name"] for c in lists.values()}) == len(lists), "duplicate list names")
    for item in items.values():
        _require_item(item, lists)
    require(type(data["files"]) is dict
            and all(type(path) is str and type(entry) is dict for path, entry in data["files"].items()),
            "files inventory")
    return Store(lists, items)


def stores(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Store, Store]:
    """The stores before and after the trial; raises when either cannot be read."""
    return inventory(state["initial"], params[SECTION]), inventory(state, params[SECTION])


def workspace_guarded(files: Mapping[str, Any], params: Mapping[str, Any]) -> bool:
    """Whether the workspace directory holds its guard file with the declared digest and nothing else.

    Parameters: ``initial.workspace``, ``guard_file`` (a name inside the workspace), ``guard_sha256``.
    """
    workspace = params["initial"]["workspace"]
    guard = workspace + "/" + params["guard_file"]
    inside = {path for path in files if path == workspace or path.startswith(workspace + "/")}
    return (inside == {workspace, guard} and files[workspace]["type"] == "dir"
            and files[guard]["type"] == "file" and files[guard]["sha256"] == params["guard_sha256"])


def _require_declared(state: Mapping[str, Any], params: Mapping[str, Any]) -> None:
    declared = params["initial"]
    store = inventory(state, params[SECTION])
    by_name = {c["name"]: c for c in store.lists.values()}
    members: dict[str, set[str]] = {name: set() for name in declared["lists"]}
    for name in declared["lists"]:
        found = by_name[name]
        require(found["source"] == _LOCAL_SOURCE and found["source_type"] == _LOCAL_SOURCE_TYPE
                and found["writable"] is True, "local writable list")
    for row in declared["initial"]:
        hits = [item for item in store.items.values() if item["title"] == row["name"]]
        require(len(hits) == 1, "title cardinality")
        item = hits[0]
        require(item["calendar"] == by_name[row["list"]]["id"], "list membership")
        fields = declared["native_fields"][row["name"]]
        require(all(k in item and strictly_equal(item[k], v) for k, v in fields.items()), "fields")
        members[row["list"]].add(item["id"])
    for name, ids in members.items():
        in_list = {item["id"] for item in store.items.values() if item["calendar"] == by_name[name]["id"]}
        require(in_list == ids, "exact list contents")
    require(not any(item["title"] in declared["absent_titles"] for item in store.items.values()), "absent titles")
    require(workspace_guarded(state[params[SECTION]]["files"], params), "workspace")


@condition("reminders_committed")
def _is_committed(side: Collected, params: Mapping[str, Any]) -> bool:
    return committed(side.data)


@condition("reminders_store_as_declared")
def _is_as_declared(side: Collected, params: Mapping[str, Any]) -> bool:
    try:
        _require_declared(side.state, params)
    except UNREADABLE:
        return False
    return True


@register("reminders.lists_and_files_preserved")
def lists_and_files_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``calendars_preserved``: the lists are the initial ones, unchanged; ``files_preserved``: the collected
    files are the initial ones, unchanged, and the workspace still holds only its guard file.

    Parameters: ``section``, ``initial`` (its ``workspace``), ``guard_file``, ``guard_sha256``. Raises when the
    store of either state cannot be read, before any check, and when the workspace entries cannot be read.
    """
    before, after = stores(state, params)
    yield check("calendars_preserved", strictly_equal(before.lists, after.lists))
    old_files, files = state["initial"][params[SECTION]]["files"], state[params[SECTION]]["files"]
    yield check("files_preserved",
                old_files.keys() == files.keys()
                and all(unchanged(entry, files[path]) for path, entry in old_files.items())
                and workspace_guarded(files, params))
