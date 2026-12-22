"""Two tasks in one trial: the state as one task's checks may see it.

Switch and insert items run two base tasks on a shared fixture. Each task's checks include "nothing else
changed" checks, which the other task's legitimate work would fail. ``own_scope`` therefore removes from a
copy of the state what the *other* task declares as its targets and this task does not: its files and
documents, the records its changes address, its playlist and imported tracks, its reminder lists. Targets that
both tasks declare stay. Nothing is added or rewritten.
"""
from __future__ import annotations

import copy
from pathlib import PurePosixPath
from typing import Any, Mapping

from .office import file_path

# Check parameters that name a file a task may create or change.
PATH_PARAMETERS = ("document", "source_path", "workbook_path", "copy_path", "output", "export_path", "merged_path",
                   "excerpt_path")
MUTABLE_PARAMETER = "mutable"
# Applications whose ``source`` parameter is the edited file itself.
SOURCE_IS_TARGET_APPS = ("textedit",)
RECORD_BUCKETS = ("batch3", "batch4", "batch5")
_IDENTITY_KEYS = ("title", "name", "label")


def target_paths(app: str, params: Mapping[str, Any]) -> set[str]:
    """Absolute paths a task declares as its own."""
    found = set(params.get(MUTABLE_PARAMETER, []))
    names = PATH_PARAMETERS + (("source",) if app in SOURCE_IS_TARGET_APPS else ())
    for name in names:
        if isinstance(params.get(name), str) and params[name].startswith("/"):
            found.add(params[name])
    return found


def target_records(params: Mapping[str, Any]) -> list[tuple]:
    """``(collection, key, value)`` of every record the task's ``changes`` add or address."""
    out = []
    for change in params.get("changes", []):
        if "add" in change:
            added = change["add"]
            key = next((k for k in _IDENTITY_KEYS if isinstance(added, dict) and k in added), None)
            out.append((change["collection"], key, added[key] if key else added))
        else:
            key = change.get("key")
            out.append((change["collection"], key, change.get("value")))
            if isinstance(change.get("set"), dict) and key in change["set"] and change["set"][key]:
                out.append((change["collection"], key, change["set"][key]))
    return out


def _is_target(row: Any, key: Any, value: Any) -> bool:
    return row.get(key) == value if key and isinstance(row, dict) else row == value


def _reminder_scope(state: Mapping[str, Any], own: Mapping[str, Any], other: Mapping[str, Any],
                    rules: Mapping[str, Any]) -> tuple[set, set, set, set]:
    """Ids of the other task's reminder lists and reminders: existing ones, and the ones it creates."""
    def lists(side: Mapping[str, Any]) -> set[str]:
        return set(side["params"].get("initial", {}).get("lists", [])) | set(side["notes"].get("reminder_lists", []))
    before = state.get("initial", {}).get("batch3", {}).get("native", {})
    current = state.get("batch3", {}).get("native", {})
    private = lists(other) - lists(own) - {rules["shared_reminder_list"]}
    created = other["notes"].get("reminder_created")

    def identified(row: Mapping[str, Any]) -> bool:
        return isinstance(row.get("id"), str) and bool(row["id"])
    existing_names = private - ({created["list"]} if created else set())
    calendars = {x["id"] for x in before.get("calendars", []) if identified(x) and x.get("name") in existing_names}
    items = {x["id"] for x in before.get("items", []) if identified(x) and x.get("calendar") in calendars
             and x.get("title") != rules["shared_reminder_title"]}
    new_calendars: set = set()
    new_items: set = set()
    if created and created["list"] in private:
        old_calendar_ids = {x.get("id") for x in before.get("calendars", [])}
        old_item_ids = {x.get("id") for x in before.get("items", [])}
        for x in current.get("calendars", []):
            if identified(x) and x["id"] not in old_calendar_ids and x.get("name") == created["list"]:
                new_calendars.add(x["id"])
                break
        for x in current.get("items", []):
            if (identified(x) and x["id"] not in old_item_ids and x.get("calendar") in new_calendars
                    and x.get("title") == created["title"]):
                new_items.add(x["id"])
                break
    return calendars, items, new_calendars, new_items


def _playlist(side: Mapping[str, Any]) -> Any:
    return side["params"].get("playlist_name", side["notes"].get("playlist"))


def own_scope(state: Mapping[str, Any], own: Mapping[str, Any], other: Mapping[str, Any],
              rules: Mapping[str, Any]) -> tuple[dict, dict]:
    """``(state without the other task's targets, what was removed)``.

    ``own`` and ``other`` describe the two tasks: ``{"app", "params", "workspace", "notes"}`` with the check
    parameters, the collected workspace directory (or None) and the task's row of the dataset's pair table.
    ``rules`` is that table's shared part.
    """
    view = copy.deepcopy(dict(state))
    excluded = target_paths(other["app"], other["params"]) - target_paths(own["app"], own["params"])
    shared_workspace = bool(own["workspace"]) and own["workspace"] == other["workspace"]
    workspace_paths = (set(other["notes"].get("workspace_paths", [])) - set(own["notes"].get("workspace_paths", []))
                       if shared_workspace else set())
    own_records = target_records(own["params"])
    records = [record for record in target_records(other["params"]) if record not in own_records]
    playlist = _playlist(other) if own["app"] == other["app"] == "music" else None
    explicit = any("playlist_name" in side["params"] for side in (own, other))
    if explicit and playlist and playlist == _playlist(own):
        playlist = None
    imported: set = set()
    reminders = own["app"] == other["app"] == "reminders"
    calendars, items, new_calendars, new_items = (_reminder_scope(state, own, other, rules) if reminders
                                                  else (set(), set(), set(), set()))
    if playlist and other["notes"].get("playlist_imports"):
        for bucket in ("batch3", "batch5"):
            native = state.get(bucket, {}).get("native", {})
            old_ids = {x["id"] for x in state.get("initial", {}).get(bucket, {}).get("native", {}).get("tracks", [])}
            for row in native.get("playlists", []):
                if row.get("name") == playlist:
                    imported.update(set(row.get("members", [])) - old_ids)

    def strip(raw: dict) -> None:
        if isinstance(raw.get("workspace_files"), dict):
            raw["workspace_files"] = {k: v for k, v in raw["workspace_files"].items() if k not in workspace_paths}
        for bucket in RECORD_BUCKETS:
            data = raw.get(bucket)
            if not isinstance(data, dict):
                continue
            if isinstance(data.get("files"), dict):
                data["files"] = {k: v for k, v in data["files"].items() if k not in excluded}
            if isinstance(data.get("documents"), list):
                data["documents"] = [d for d in data["documents"]
                                     if file_path(d.get("url", d.get("path", ""))) not in excluded]
            if playlist and isinstance(data.get("native"), dict):
                native = data["native"]
                native["playlists"] = [p for p in native.get("playlists", []) if p.get("name") != playlist]
                native["tracks"] = [t for t in native.get("tracks", []) if t.get("id") not in imported]
            if reminders and bucket == "batch3" and isinstance(data.get("native"), dict):
                native = data["native"]
                for key, existing, created in (("calendars", calendars, new_calendars), ("items", items, new_items)):
                    if not isinstance(native.get(key), list):
                        continue
                    remaining = set(created)
                    kept = []
                    for row in native[key]:
                        ident = row.get("id")
                        if ident in existing:
                            continue
                        if ident in remaining:
                            remaining.remove(ident)
                            continue
                        kept.append(row)
                    native[key] = kept
            for collection, key, value in records:
                if isinstance(data.get(collection), list):
                    data[collection] = [r for r in data[collection] if not _is_target(r, key, value)]
        for field, directory in rules["directories"].items():
            if isinstance(raw.get(field), list):
                names = {PurePosixPath(p).name for p in excluded if str(PurePosixPath(p).parent) == directory}
                raw[field] = [x for x in raw[field] if x not in names and x not in excluded]
        if isinstance(raw.get("initial"), dict):
            strip(raw["initial"])
    strip(view)
    scope = {"counterpart_paths": sorted(excluded | workspace_paths),
             "counterpart_objects": [list(record) for record in records],
             "counterpart_playlist": playlist, "counterpart_import_ids": sorted(imported)}
    if reminders:
        scope.update(counterpart_reminder_calendar_ids=sorted(calendars),
                     counterpart_reminder_item_ids=sorted(items),
                     counterpart_new_reminder_calendar_ids=sorted(new_calendars),
                     counterpart_new_reminder_item_ids=sorted(new_items))
    return view, scope
