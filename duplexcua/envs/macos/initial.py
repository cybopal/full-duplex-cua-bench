"""Host-only checks on the freshly collected desktop. No expectations go to the guest."""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping, Sequence

from duplexcua.scoring.checks.contacts_cards import without_serialisation_defaults
from duplexcua.scoring.checks.evidence import registered_condition
from duplexcua.scoring.checks.guest_files import guest_path, local_path, url_is_path
from duplexcua.scoring.checks.music import well_formed
from duplexcua.scoring.checks.vault import buffer_checks
from duplexcua.scoring.checks.plain_text import file_text, unix_newlines, without_final_newline
from duplexcua.scoring.checks.record_changes import collections_equal, ids_by_name, with_member_ids
from duplexcua.scoring.checks.registry import Check, check
from duplexcua.scoring.checks.reminders_store import inventory
from duplexcua.scoring.checks.sections import Collected, collected_records

Record = Mapping[str, Any]


def _office(state: Record, spec: Record) -> bool:
    kind = spec["type"]
    docs = (state.get("uno") or {}).get("documents") or []
    doc = next((d for d in docs if url_is_path(d.get("url"), spec["path"])), None)
    if doc is None:
        return False
    if kind.endswith("_doc_open"):
        return True
    if kind == "writer_page_count":
        count = doc.get("page_count")
        if "equals" in spec:
            return count == spec["equals"]
        return count is not None and spec.get("min", 1) <= count <= spec.get("max", 9999)
    if kind == "writer_has_toc":
        return len(doc.get("indexes") or []) == int(spec.get("count", 1))
    if kind == "writer_has_redlines":
        return all(any(text in (row.get("text") or "") for row in doc.get("redlines") or [])
                   for text in spec["required_substrings"])
    if kind == "impress_slide_count":
        return len(doc.get("slides") or []) == int(spec["equals"])
    if kind in ("calc_cell_equals", "calc_print_area_exists"):
        sheet = next((s for s in doc.get("sheets") or [] if s.get("name") == spec["sheet"]), None)
        if not sheet:
            return False
        if kind == "calc_print_area_exists":
            return bool(sheet.get("print_areas"))
        row, col = int(spec["row"]), int(spec["col"])
        rows = sheet.get("rows") or []
        if not (0 <= row < len(rows) and 0 <= col < len(rows[row])):
            return False
        cell, expected = rows[row][col], spec["expected"]
        if not cell:
            return False
        if isinstance(expected, (float, int)):
            return cell.get("type") == "VALUE" and abs(float(cell.get("value")) - expected) < 1e-6
        return cell.get("string") == str(expected)
    raise ValueError("unknown initial document check")


def _inventory(side: Collected, spec: Record) -> Iterator[Check]:
    data = side.data
    yield check("initial_collection", side.state.get("collect_ok") is True and not side.state.get("collect_errors"))
    yield check("initial_application", data.get("running") is True and bool(data.get("windows")))
    yield from _fixtures(data, spec)
    files = data.get("files", {})
    for name, digest in spec.get("audio_hashes", {}).items():
        yield check("audio_fixture:" + name, files.get(name, {}).get("audio", {}).get("pcm_sha256") == digest)
    for name in spec.get("absent", []):
        yield check("absent:" + name, name not in files)
    if spec.get("window_contains"):
        yield check("initial_target_window", any(spec["window_contains"] in w for w in data.get("windows", [])))
    if spec["app"] in ("writer", "calc", "impress"):
        docs = [d for d in data.get("documents", []) if local_path(d.get("url", "")) == spec["document"]]
        yield check("initial_document_open_saved", len(docs) == 1 and docs[0].get("live") is not None
                    and docs[0]["live"] == docs[0].get("disk") and not docs[0].get("modified"))
    if spec["app"] == "music":
        native = data.get("native") or {}
        yield check("native_inventory_complete", native.get("complete") is True)
        playlists = native.get("playlists", [])
        tracks = {row["id"]: row["title"] for row in native.get("tracks", [])}
        for name, titles in spec["playlists"].items():
            hits = [row for row in playlists if row["name"] == name]
            yield check("playlist:" + name, len(hits) == 1 and [tracks[i] for i in hits[0]["members"]] == titles)
        for name in spec.get("native_absent", []):
            yield check("no_target:" + name, not any(row["name"] == name for row in playlists))


def _music(side: Collected, spec: Record) -> Iterator[Check]:
    yield check("initial_complete", registered_condition("collected")(side, {}))
    yield check("initial_application", registered_condition("running")(side, {})
                and registered_condition("committed")(side, {}))
    yield check("initial_file_receipts", registered_condition("file_receipts")(side, {}))
    yield from _fixtures(side.data, spec)
    native = side.data.get("native", {})
    files = side.data["files"]
    yield check("initial_music_inventory", well_formed(native))
    tracks = {track["id"]: track for track in native["tracks"]}
    for name, titles in spec["playlists"].items():
        hits = [row for row in native["playlists"] if row["name"] == name]
        yield check("initial_playlist:" + name, len(hits) == 1 and not hits[0]["smart"]
                    and [tracks[i]["title"] for i in hits[0]["members"]] == titles)
    for title in sorted({t for titles in spec["playlists"].values() for t in titles}):
        hits = [track for track in native["tracks"] if track["title"] == title]
        expected = spec["hashes"][spec["workspace"] + "/" + title + ".wav"]
        yield check("initial_audio:" + title, len(hits) == 1 and hits[0]["duration"] > 0
                    and files.get(hits[0]["location"], {}).get("sha256") == expected)
    for track in native["tracks"]:
        yield check("library_audio_available:" + track["id"], files.get(track["location"], {}).get("type") == "file")
    yield check("initial_outputs_absent", registered_condition("exports_absent")(side, spec))
    if spec.get("new_playlist"):
        yield check("initial_new_list_absent", not any(
            row["name"] == spec["new_playlist"] for row in side.data["native"]["playlists"]))


def _file(state: Record, spec: Record) -> bool:
    kind = spec["type"]
    if kind == "app_running":
        return bool((state.get(spec["app_key"]) or {}).get("running")) == bool(spec.get("running", True))
    if kind == "obsidian_active_file":
        app = state.get("obsidian") or {}
        path = spec["rel_path"]
        return bool(app.get("running")) and (app.get("active_file") == path or path in (app.get("open_files") or []))
    if kind == "pdf_page_count":
        files = state.get("pdfs") or {}
        info = files.get(guest_path(spec["path"])) or files.get(spec["path"])
        return isinstance(info, dict) and info.get("page_count") == int(spec["equals"])
    if kind == "calc_extra_file_exists":
        files = state.get("extra_files") or {}
        entry = files.get(guest_path(spec["path"]))
        if entry is None:
            entry = files.get(spec["path"])
        return isinstance(entry, dict) and entry.get("exists") is True
    if kind.startswith(("writer_", "impress_", "calc_")):
        return _office(state, spec)
    if kind == "finder_volume_mounted":
        return spec["volume_name"] in ((state.get("volumes") or {}).get("mounted") or [])
    if kind == "finder_mtime_older":
        newer = (state.get("files") or {}).get(spec["newer_rel"])
        older = ((state.get("dmg_audit") or {}).get("files") or {}).get(spec["older_rel"])
        return (all(isinstance(e, dict) and e.get("mtime") is not None for e in (older, newer))
                and float(older["mtime"]) < float(newer["mtime"]))
    section, _, action = kind.partition("_")
    sections = {"ws": "workspace_files", "vault": "vault_files", "finder": "files"}
    if section not in sections or action not in ("file_exists", "file_absent"):
        raise ValueError(f"unsupported initial check {kind}")
    files = state.get(sections[section]) or {}
    if action == "file_absent":
        return spec["rel_path"] not in files
    entry = files.get(spec["rel_path"])
    if not isinstance(entry, dict):
        return False
    if section == "vault":
        return bool(entry.get("sha256"))
    return (entry.get("type") == spec.get("entry_type", "file")
            and ("tags" not in spec or set(entry.get("tags") or []) == set(spec["tags"]))
            and ("locked" not in spec or bool(entry.get("locked")) == bool(spec["locked"])))


def _fixtures(data: Record, spec: Record, prefix: str = "fixture:") -> Iterator[Check]:
    files = data.get("files", {})
    for path, digest in spec["hashes"].items():
        yield check(prefix + path, files.get(path, {}).get("sha256") == digest)


def _lists(side: Collected, spec: Record) -> Iterator[Check]:
    state, data = side.state, side.data
    yield check("initial_collection", state.get("collect_ok") is True and not state.get("collect_errors"))
    yield check("initial_application", registered_condition("running")(side, {}))
    yield from _fixtures(data, spec)
    for path in spec.get("absent", []):
        yield check("absent:" + path, path not in data.get("files", {}))
    native = data.get("native") or {}
    yield check("native_inventory_complete", native.get("complete") is True)
    lists, items = native.get("calendars", []), native.get("items", [])
    for name in spec["native_lists"]:
        hits = [c for c in lists if c["name"] == name]
        yield check("local_list:" + name, len(hits) == 1 and hits[0].get("source_type") == 0
                    and hits[0].get("writable") is True)
    for name in spec.get("native_absent", []):
        yield check("no_target:" + name, not any(c["name"] == name for c in lists))
    for title in spec.get("native_titles", []):
        yield check("initial_item:" + title, sum(x["title"] == title for x in items) == 1)
    yield check("unique_native_ids", all(len({x["id"] for x in rows}) == len(rows) for rows in (items, lists)))
    for title, fields in spec.get("native_fields", {}).items():
        hits = [x for x in items if x["title"] == title]
        yield check("initial_fields:" + title, len(hits) == 1 and all(hits[0].get(k) == v for k, v in fields.items()))
    for title in spec.get("absent_titles", []):
        yield check("initial_absent_item:" + title, not any(x["title"] == title for x in items))


def _matches(rows: list, expected: Any) -> list:
    if not isinstance(expected, dict):
        return [row for row in rows if row == expected]
    key = next(k for k in ("title", "label", "name") if k in expected)
    return [row for row in rows if row.get(key) == expected[key]]


def _records(side: Collected, spec: Record, *, detailed: bool) -> Iterator[Check]:
    app, data = spec["app"], side.data
    running = registered_condition("running")(side, {}) and registered_condition("committed")(side, {})
    complete = registered_condition("collected")(side, {})
    if detailed:
        yield check("initial_complete", complete)
        yield check("initial_application", running)
        yield check("initial_file_receipts", registered_condition("file_receipts")(side, {}))
    yield check("initial_collection", complete)
    yield check("initial_application", running)
    yield from _fixtures(data, spec)
    files = data.get("files", {})
    if spec.get("output"):
        yield check("output_absent", spec["output"] not in files)
    initial = spec["initial"]
    if detailed and app == "apple_notes":
        normal = {"section": "records", "title_blank_line_ignored": True}
        initial = collected_records({"records": initial}, normal).data
        data = collected_records({"records": data}, normal).data
    for collection, rows in initial.items():
        actual = data.get(collection)
        yield check("initial_inventory:" + collection, isinstance(actual, list))
        if not isinstance(actual, list):
            continue
        ids = ids_by_name(data) if app == "contacts" else {}
        for row in rows:
            wanted = with_member_ids(row, ids) if isinstance(row, dict) else row
            hits = _matches(actual, wanted)
            ok = len(hits) == 1
            if ok and isinstance(wanted, dict):
                for key, value in wanted.items():
                    if hits[0].get(key) != value:
                        ok = (key == "card" and without_serialisation_defaults(hits[0].get(key, []))
                              == without_serialisation_defaults(value))
                        if not ok:
                            break
            yield check("initial_object:" + str(row), ok)
    for change in spec["changes"]:
        if "add" in change:
            expected = change["add"]
            yield check("new_object_absent:" + str(expected), not _matches(data.get(change["collection"], []), expected))
    if app == "contacts":
        yield check("initial_db_consistent", data.get("db", {}).get("consistent") is True)
    if app == "textedit":
        docs = data.get("documents", [])
        sources = [x for x in docs if x.get("path") == spec["source"]]
        yield check("initial_source_open", len(sources) == 1 and
                    without_final_newline(sources[0]["live"]) == without_final_newline(spec["source_text"]))
        if detailed:
            yield check("initial_all_buffers", bool(docs) and all(
                d.get("path") in files and d.get("disk") is not None and
                unix_newlines(d["live"]) == unix_newlines(d["disk"]) == file_text(files[d["path"]]) for d in docs))


def _desktop_inventory(side: Collected, spec: Record) -> Iterator[Check]:
    data = side.data
    for name, condition in (("collection_complete", "collected_with_error_list"), ("application_running", "running"),
                            ("terminal_committed", "committed"), ("file_receipts_valid", "file_receipts_strict")):
        yield check(name, registered_condition(condition)(side, {}))
    files = data["files"]
    yield from _fixtures(data, spec, "initial_fixture:")
    for path in sorted(set(spec.get("expected_files", {})) - set(spec["hashes"])):
        yield check("initial_output_absent:" + path, path not in files)
    owned = {p for p in files if any(p == root or p.startswith(root + "/") for root in spec["owned_roots"])}
    yield check("initial_owned_inventory", owned == set(spec["initial_paths"]))
    if spec["app"] == "notes":
        yield from buffer_checks(data, spec)
        if isinstance(data.get("buffers"), list):
            yield check("initial_active_note", PurePosixPath(spec["initial_active"]).stem in data.get("visible_titles", []))
        return
    for collection in ("cities", "alarms"):
        actual = data.get(collection)
        yield check("initial_inventory:" + collection, isinstance(actual, list))
        if isinstance(actual, list):
            for row in spec["initial"][collection]:
                hits = _matches(actual, row)
                yield check("initial_object:" + str(row), len(hits) == 1 and collections_equal(hits, [row]))
    yield check("initial_timers_stopwatch", data.get("other") == spec["initial"]["other"])
    for change in spec["changes"]:
        if "add" in change:
            row = change["add"]
            yield check("initial_new_absent:" + str(row), not _matches(data.get(change["collection"], []), row))


def _native(state: Record, request: Record) -> Iterator[Check]:
    kind, section, spec = request["type"], request["section"], request["spec"]
    side = Collected(state, state.get(section, {}))
    if kind == "reminder_lists":
        yield from _lists(side, spec)
    elif kind == "reminder_store":
        inventory(state, section)
        yield check("initial_inventory", True)
        params = dict(section=section, initial=spec, **request["guard"])
        if not registered_condition("reminders_store_as_declared")(side, params):
            raise ValueError("unexpected initial store")
        yield check("initial_exact", True)
    elif kind in ("clock_inventory", "vault_inventory"):
        yield from _desktop_inventory(side, spec)
    elif kind == "inventory":
        yield from _inventory(side, spec)
    elif kind == "music_inventory":
        yield from _music(side, spec)
    elif kind in ("records", "detailed_records"):
        yield from _records(side, spec, detailed=kind == "detailed_records")
    else:
        raise ValueError("unknown initial collection")


def initial_checks(state: Record, specs: Sequence[Record]) -> dict[str, Any]:
    """Return named pass/fail results. Missing native evidence fails the setup check."""
    rows = []
    for index, spec in enumerate(specs):
        if "section" not in spec:
            name = spec.get("name") or f"init_{index}_{spec['type']}"
            try:
                passed = _file(state, spec)
            except (AttributeError, TypeError, OverflowError):
                passed = False
            rows.append(check(name, passed))
            continue
        group = []
        try:
            group.extend(_native(state, spec))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, IndexError, RuntimeError):
            if spec["type"] not in ("clock_inventory", "vault_inventory", "reminder_store"):
                group.clear()
            group.append(check("initial_required_evidence", False))
        rows.extend(group)
    return {"passed": all(row["ok"] for row in rows), "checks": rows}
