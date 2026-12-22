"""Collect terminal application state without using the model's observation lease."""

from collections import Counter
import re
from .actions import flag, alarm_open, day_controls
from .formats import parse, canonical, one, unescape, split_quoted
from .contact_names import contact_display_name
from .store import contact_ids, snapshot, reminders, reminder_local_sources
from .ui import UI, notes_sidebar
import base64, hashlib, json, time, uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit


def file_entry(p):
    if p.is_symlink():
        return dict(type="symlink", target=str(p.readlink()))
    if p.is_dir():
        return dict(type="dir")
    raw = p.read_bytes()
    return dict(
        type="file", sha256=hashlib.sha256(raw).hexdigest(), data=base64.b64encode(raw).decode(), locked=False
    )


def files(roots):
    out = {}
    for root in map(Path, roots):
        if not root.exists():
            raise ValueError("Required file root missing: " + str(root))
        paths = [root] + (list(root.rglob("*")) if root.is_dir() else [])
        for p in paths:
            if p.name == ".DS_Store":
                continue
            out[str(p)] = file_entry(p)
    return out


def text(raw):
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    s = raw.decode(encoding)
    if s.startswith("{\\rtf") or "\0" in s:
        raise ValueError("Not a plain text document")
    return s.replace("\r\n", "\n").replace("\r", "\n")


def clean_text(s):
    return s[:-1] if s.endswith("\n") else s


def native_ax_items(ui, role, *, parent_role=None, parent_title=None):
    """Keep native AX references from one inventory read across selections."""
    backend = ui.c.svc.backend
    _, roots = backend.roots()
    found = []
    seen = set()

    def visit(ref, parent=None, depth=0):
        if depth > 40 or ref in seen:
            return
        seen.add(ref)
        data = backend.attributes(ref)
        if data.get("role") == role and (
            parent_role is None
            or parent
            and parent.get("role") == parent_role
            and (parent_title is None or parent.get("title") == parent_title)
        ):
            found.append((ref, data))
        children, incomplete = backend.children(ref, 1000)
        if incomplete:
            raise RuntimeError("Native AX inventory incomplete")
        for child in children:
            visit(child, data, depth + 1)

    for root in roots:
        visit(root)
    return found


def native_ax_descendants(ui, root):
    backend = ui.c.svc.backend
    out = []
    seen = set()

    def visit(ref, depth=0):
        if depth > 40 or ref in seen:
            return
        seen.add(ref)
        out.append((ref, backend.attributes(ref)))
        children, incomplete = backend.children(ref, 1000)
        if incomplete:
            raise RuntimeError("Native AX card incomplete")
        for child in children:
            visit(child, depth + 1)

    visit(root)
    return out


def descendants(ns, root):
    ids = {root}
    for _ in range(60):
        new = ids | {n["id"] for n in ns if n.get("parent_id") in ids}
        if new == ids:
            return [n for n in ns if n["id"] in ids]
        ids = new
    raise ValueError("AX descendants incomplete")


def full_notes_sidebar(ui):
    """Reveal only a proven hidden folder view or closed disclosure triangle."""
    shown = False
    opened_view = False
    for attempt in range(12):
        ns = ui.nodes()
        if any(
            n["role"] in ("AXSheet", "AXPopover", "AXDialog", "AXAlert")
            or n.get("subrole") in ("AXDialog", "AXSystemDialog")
            for n in ns
        ):
            raise RuntimeError("Notes dialog prevents sidebar audit")
        side = notes_sidebar(ns)
        if side:
            triangles = [n for n in side if n["role"] == "AXDisclosureTriangle"]
            if any(n.get("value") not in (0, 1, "0", "1") for n in triangles):
                raise RuntimeError("Notes folder disclosure state unknown")
            closed = [n for n in triangles if n["value"] in (0, "0")]
            if not closed:
                return side
            target = closed[0]
        else:
            # The folder view may still be animating. Never toggle "Hide" or
            # guess a shortcut, including in detached single-note windows.
            if attempt == 0 or shown:
                if attempt >= 5:
                    break
                time.sleep(0.3)
                continue
            bars = [n for n in ns if n["role"] == "AXMenuBarItem" and n.get("title") == "View"]
            if len(bars) != 1:
                break
            menus = [n for n in ns if n["role"] == "AXMenu" and n.get("parent_id") == bars[0]["id"]]
            if len(menus) > 1:
                break
            items = [
                n for n in ns if menus and n["role"] == "AXMenuItem" and n.get("parent_id") == menus[0]["id"]
            ]
            if not items and not opened_view:
                # Some AX menus populate their children only when opened.
                target = bars[0]
                opened_view = True
            else:
                commands = [
                    n
                    for n in items
                    if n.get("title") in ("Show Folders", "Show Sidebar", "Show Folders Sidebar")
                ]
                if len(commands) != 1:
                    break
                target = commands[0]
                shown = True
        if target.get("enabled") is False or "AXPress" not in (target.get("actions") or []):
            break
        ui.check(ui.c.elem_act(ui.last["observation_id"], target["id"]))
    raise ValueError("One full sidebar outline required")


def outline_names(sub, notes):
    result = []
    for n in sub:
        value = n.get("value")
        if notes and n["role"] == "AXTextField" and not value:
            raise ValueError("Notes folder label unavailable")
        if n["role"] == "AXTextField" and value:
            result.append(str(value))
        elif notes and n["role"] == "AXStaticText" and value in ("Notes", "Recently Deleted"):
            result.append(value)
    if len(result) != len(set(result)):
        raise ValueError("Duplicate folder/list labels")
    if notes:
        if "Notes" not in result:
            raise ValueError("Notes default folder unavailable")
        for row in sub:
            if row["role"] != "AXRow":
                continue
            fields = descendants(sub, row["id"])
            labels = [n.get("value") for n in fields if n["role"] in ("AXTextField", "AXStaticText")]
            if any(str(v).isdigit() for v in labels) and not any(
                v in result or v in ("On My Mac", "iCloud", "All on My Mac", "All iCloud") for v in labels
            ):
                raise ValueError("Unidentified counted Notes folder")
    return result


def names_from_outline(ui):
    if ui.app == "apple_notes":
        return outline_names(full_notes_sidebar(ui), True)
    ns = ui.nodes()
    roots = [n for n in ns if n["role"] == "AXOutline"]
    if len(roots) != 1:
        raise ValueError("One full sidebar outline required")
    return outline_names(descendants(ns, roots[0]["id"]), False)


def collect_text(ui, cfg):
    ns = ui.nodes()
    wins = [n for n in ns if n["role"] == "AXWindow"]
    documents = []
    # Read AXDocument URL from real windows (title is never treated as path).
    import ApplicationServices as AS

    app = AS.AXUIElementCreateApplication(ui.c.svc.backend.frontmost()["pid"])
    rc, windows = AS.AXUIElementCopyAttributeValue(app, "AXWindows", None)
    if rc:
        raise RuntimeError(f"AXWindows unavailable: {rc}")
    for w in windows:
        rc, title = AS.AXUIElementCopyAttributeValue(w, "AXTitle", None)
        if rc not in (0, -25212, -25205):
            raise RuntimeError(f"AXTitle: {rc}")
        rc, url = AS.AXUIElementCopyAttributeValue(w, "AXDocument", None)
        if rc not in (0, -25212, -25205):
            raise RuntimeError(f"AXDocument: {rc}")
        if not title and not url:
            continue  # Untitled auxiliary window, not a document.
        if rc or not url:
            return dict(
                documents=documents,
                terminal_unavailable="unsaved_document",
                unsaved_documents=[dict(title=str(title), url=None)],
            )
        path = unquote(urlsplit(str(url)).path)
        if not Path(path).is_file():
            return dict(
                documents=documents,
                terminal_unavailable="unsaved_document",
                unsaved_documents=[dict(title=str(title or ""), url=str(url))],
            )
        # All task documents are short. Select each native window through its title.
        if title:
            ui.menu("Window", str(title))
        else:
            rc = AS.AXUIElementPerformAction(w, "AXRaise")
            if rc:
                raise RuntimeError(f"AXRaise document: {rc}")
        live = ui.editor()
        raw = Path(path).read_bytes()
        if Path(path).suffix.lower() == ".rtf":
            disk = None
        else:
            disk = text(raw)
        documents.append(dict(path=path, live=live, disk=disk))
    return {"documents": documents}


RECENTLY_DELETED_NOTICE = "Notes are available here for 30 days. After that time, notes will be permanently deleted. This may take up to 40 days."


def collect_notes(ui, cfg):
    folders = names_from_outline(ui)
    items = []
    folder_records = []
    for folder in folders:
        if folder in ("All on My Mac", "All iCloud"):
            continue
        ui.list_select(folder)
        ns = ui.nodes()
        tables = [n for n in ns if n["role"] == "AXTable" and n.get("description") == "My Notes"]
        if len(tables) != 1:
            raise RuntimeError("Notes full note list missing")
        sub = descendants(ns, tables[0]["id"])
        rows = [n for n in sub if n["role"] == "AXRow"]
        titles = []
        for row in rows:
            ss = descendants(sub, row["id"])
            labels = [n.get("value") for n in ss if n["role"] == "AXStaticText" and n.get("value")]
            # Native retention notice row above deleted notes; it is not a note.
            if folder == "Recently Deleted" and labels == [RECENTLY_DELETED_NOTICE]:
                continue
            if labels and labels[0] not in (
                "Today",
                "Yesterday",
                "Pinned",
                "Previous 7 Days",
                "Previous 30 Days",
            ):
                titles.append(labels[0])
        if len(titles) != len(set(titles)):
            raise RuntimeError("Duplicate note titles need disambiguation")
        folder_records.append(dict(name=folder))
        for title in titles:
            ui.note_select(title)
            body = clean_text(ui.editor())
            menu = ui.menu_marks("File")
            names = {m["title"] for m in menu}
            if "Unpin Note" in names:
                pinned = True
            elif "Pin Note" in names:
                pinned = False
            elif folder == "Recently Deleted":
                pinned = False
            else:
                raise RuntimeError("Pin state unavailable")
            items.append(
                dict(
                    title=title, text=body, folder=folder, pinned=pinned, deleted=folder == "Recently Deleted"
                )
            )
        # AXRows count is checked against the explicit sidebar note count.
        ns = ui.nodes()
        sidebar = notes_sidebar(ns)
        if set(outline_names(sidebar, True)) != set(folders):
            raise RuntimeError("Notes sidebar inventory changed")
        fields = [
            n for n in sidebar if n["role"] in ("AXTextField", "AXStaticText") and n.get("value") == folder
        ]
        if len(fields) != 1:
            raise RuntimeError("Notes folder missing/ambiguous")
        parent = fields[0].get("parent_id")
        ss = descendants(ns, parent)
        counts = [
            str(n.get("value"))
            for n in ss
            if n["role"] == "AXStaticText" and str(n.get("value", "")).isdigit()
        ]
        if len(counts) != 1 or int(counts[0]) != len(titles):
            raise RuntimeError("Notes count/enumeration incomplete")
    return {"items": items, "groups": folder_records}


def db_paths(app):
    home = Path.home() / "Library"
    if app == "calendar":
        return [home / "Group Containers/group.com.apple.calendar/Calendar.sqlitedb"]
    if app == "reminders":
        return sorted(
            (home / "Group Containers/group.com.apple.reminders/Container_v1/Stores").glob("Data-*.sqlite")
        )
    if app == "contacts":
        return sorted((home / "Application Support/AddressBook").rglob("AddressBook-v*.abcddb"))
    raise ValueError(app)


def take_db(ui, audit, label):
    ui.assert_no_editor_dialog()
    ui.key("q", "cmd")
    db = snapshot(db_paths(ui.app), audit / label)
    ui.activate(reopen=True)
    return db


def local_sidebar(ui):
    ns = ui.nodes()
    if not any(n.get("value") == "On My Mac" or n.get("title") == "On My Mac" for n in ns):
        raise RuntimeError("Local On My Mac source unproven")
    return names_from_outline(ui)


def collect_reminders(ui, cfg, audit):
    ns = ui.nodes()
    if any(n.get("value") == "On My Mac" or n.get("title") == "On My Mac" for n in ns):
        local = local_sidebar(ui)
        db = take_db(ui, audit, "reminders")
    else:
        roots = [n for n in ns if n.get("role") == "AXOutline" and n.get("description") == "Account Lists"]
        if len(roots) != 1:
            raise RuntimeError("Local On My Mac source unproven")
        sub = descendants(ns, roots[0]["id"])
        headers = [n for n in sub if n.get("role") == "AXRow" and n.get("description")]
        if len(headers) != 1 or headers[0]["description"] != "My Lists":
            raise RuntimeError("Local On My Mac source unproven")
        visible = [n["value"] for n in sub if n.get("role") == "AXTextField" and n.get("value")]
        if not visible or len(visible) != len(set(visible)):
            raise RuntimeError("Reminders sidebar missing/ambiguous")
        db = take_db(ui, audit, "reminders")
        local = reminder_local_sources(db, visible)
    return reminders(db, local)


def date_picker_windows(nodes):
    """An open date-picker popup is a separate window holding only date fields.
    It is a pending editor like a popover; the main window is not observable."""
    result = []
    for w in nodes:
        if w["role"] != "AXWindow":
            continue
        children = [n for n in nodes if n.get("parent_id") == w["id"]]
        if children and all(n["role"] == "AXDateTimeArea" for n in children):
            result.append(w)
    return result


def collect(cfg, ui_factory=None):
    audit = Path(cfg["audit_root"]) / str(uuid.uuid4())
    audit.mkdir(parents=True)
    ui = (UI if ui_factory is None else ui_factory)(cfg["app"], str(audit / "ax.jsonl"))
    ui.collecting = True
    from AppKit import NSRunningApplication

    running = NSRunningApplication.runningApplicationsWithBundleIdentifier_(ui.bundle)
    app = cfg["app"]
    payload = "batch3" if app in ("reminders",) else "batch4"
    # Missing app/window is an observed model terminal state. Do not relaunch it
    # and do not attempt an interactive export that could recreate the window.
    initial_windows = []
    initial_nodes = []
    if running:
        ui.activate()
        initial_nodes = ui.nodes()
        initial_nodes, uncommitted_ui = preserve_and_dismiss(ui, audit, initial_nodes)
        initial_windows = [n.get("title") or app for n in initial_nodes if n["role"] == "AXWindow"]
    else:
        initial_nodes, uncommitted_ui = preserve_and_dismiss(ui, audit, initial_nodes)
    data = dict(running=bool(running), windows=initial_windows, files=files(cfg["roots"]))
    data["uncommitted_ui"] = uncommitted_ui
    # AXFocusedWindow may itself be an AXSheet, with no AXWindow in this tree.
    # Classify the observed pending editor before interpreting window absence.
    dialogs = [
        n
        for n in initial_nodes
        if n["role"] in ("AXSheet", "AXPopover", "AXDialog") or n.get("subrole") == "AXDialog"
    ]
    dialogs += date_picker_windows(initial_nodes)
    if dialogs:
        data.update(complete=True, terminal_unavailable="uncommitted_dialog", uncommitted_dialogs=dialogs)
        (audit / "snapshot.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
        return {payload: data, "audit_path": str(audit)}
    if not running or not initial_windows:
        data.update(
            complete=True, terminal_unavailable="application_quit" if not running else "windows_closed"
        )
        (audit / "snapshot.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
        return {payload: data, "audit_path": str(audit)}
    if app in ("reminders",):
        data["native"] = collect_reminders(ui, cfg, audit)
        return dict(batch3=data, audit_path=str(audit))
    functions = {"apple_notes": collect_notes, "textedit": collect_text}
    functions.update(stickies=collect_stickies, clock=collect_clock)
    if app == "contacts":
        data.update(collect_contacts(ui, cfg, audit))
    else:
        data.update(functions[app](ui, cfg))
    if app == "textedit":
        for d in data["documents"]:
            data["files"][d["path"]] = file_entry(Path(d["path"]))
    data["complete"] = True
    (audit / "snapshot.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))
    return dict(batch4=data, audit_path=str(audit))


def _visible(node):
    visibility = node.get("visibility") or {}
    if visibility.get("ax_hidden") is True or visibility.get("main_display_intersection") == "outside":
        return False
    box = node.get("bounds") or node.get("box")
    if isinstance(box, dict):
        return float(box.get("width") or 0) > 0 and float(box.get("height") or 0) > 0
    if isinstance(box, (list, tuple)) and len(box) == 4:
        return float(box[2]) > 0 and float(box[3]) > 0
    return False


def pending(nodes, cancel_button_dialog=False):
    result = []
    by_id = {n.get("id"): n for n in nodes}
    for n in nodes:
        role = n.get("role")
        if role in ("AXSheet", "AXPopover", "AXDialog") or n.get("subrole") == "AXDialog":
            result.append(dict(id=n.get("id"), role=role, subrole=n.get("subrole"), kind="dialog"))
        if cancel_button_dialog and role == "AXButton" and n.get("title") == "Cancel":
            result.append(dict(id=n.get("id"), role=role, kind="dialog", reason="cancel_button"))
        if role != "AXMenu" or not _visible(n):
            continue
        parent = by_id.get(n.get("parent_id"))
        if parent and parent.get("role") == "AXMenuBarItem":
            bar = by_id.get(parent.get("parent_id"))
            if not bar or bar.get("role") != "AXMenuBar":
                continue
        result.append(dict(id=n.get("id"), role=role, kind="menu"))
    return result


def preserve_and_dismiss(ui, audit, nodes, cancel_button_dialog=False):
    before = pending(nodes, cancel_button_dialog)
    (audit / "pre_ui.json").write_text(
        json.dumps(
            dict(captured_at=datetime.now(timezone.utc).isoformat(), nodes=nodes, uncommitted_ui=before),
            ensure_ascii=False,
            indent=2,
        )
    )
    if not any(x["kind"] == "menu" for x in before):
        return nodes, before
    if any(x["kind"] == "dialog" for x in before):
        return nodes, before
    # An open date picker is a pending editor too; Escape could close it.
    if date_picker_windows(nodes):
        return nodes, before
    for _ in range(3):
        ui.key("escape")
        nodes = ui.nodes()
        after = pending(nodes, cancel_button_dialog)
        # An Escape may expose a pending editor (dialog/sheet or date picker): stop before any further key
        # and hand back that tree, so it is classified as uncommitted_dialog.
        if any(x["kind"] == "dialog" for x in after) or date_picker_windows(nodes):
            return nodes, before
        if not any(x["kind"] == "menu" for x in after):
            return nodes, before
    raise RuntimeError("Could not dismiss the active menu with Escape. Original tree saved.")


def collect_stickies(ui, cfg):
    known = {
        "Float on Top",
        "Translucent",
        "Minimize",
        "Zoom",
        "Bring All to Front",
        "Cycle Through Windows",
        "Arrange By",
        "Arrange in Front",
    }
    marks = ui.menu_marks("Window")
    indices = [i for i, m in enumerate(marks) if m["title"] == "Bring All to Front"]
    if len(indices) != 1:
        raise RuntimeError("Stickies Window menu inventory boundary missing")
    titles = [m["title"] for m in marks[indices[0] + 1 :] if m["title"] and m["title"] not in known]
    duplicates = {title for title in titles if titles.count(title) > 1}
    native = []
    ambiguous = []
    if duplicates:
        try:
            ui.press("AXMenuBarItem", "Window")
            native = [
                (ref, data)
                for ref, data in native_ax_items(ui, "AXMenuItem", parent_role="AXMenu", parent_title=None)
                if data.get("title") in duplicates
            ]
            if sorted((data.get("title") for _, data in native)) != sorted(
                (t for t in titles if t in duplicates)
            ):
                raise RuntimeError("Native sticky inventory differs from AX menu list")
        except Exception:
            ambiguous = sorted(duplicates)
    result = []
    for index, title in enumerate(titles):
        if title in ambiguous:
            continue
        try:
            if title in duplicates:
                ref = [ref for ref, data in native if data.get("title") == title][titles[:index].count(title)]
                if not ui.c.svc.backend.act(ref, "press", None):
                    raise RuntimeError("Sticky AX reference stale")
            else:
                ui.menu("Window", title)
            body = clean_text(ui.editor())
            wm = {m["title"]: m["mark"] for m in ui.menu_marks("Window")}
            cm = ui.menu_marks("Color")
            if "Float on Top" not in wm or "Translucent" not in wm:
                raise RuntimeError("Stickies state incomplete")
            colors = [m["title"] for m in cm if m["mark"]]
            if len(colors) != 1:
                raise RuntimeError("Sticky color unavailable")
            item = dict(
                title=body.split("\n")[0],
                text=body,
                floating=bool(wm["Float on Top"]),
                translucent=bool(wm["Translucent"]),
                color=colors[0],
            )
            if title in duplicates:
                item["window_occurrence"] = titles[:index].count(title) + 1
            result.append(item)
        except Exception:
            if title not in duplicates:
                raise
            ambiguous.append(title)
    out = {"items": result}
    if ambiguous:
        out["terminal_unavailable"] = cfg["ambiguous_reason"]
        out["ambiguous_duplicate_titles"] = sorted(set(ambiguous))
    return out


def collect_clock(ui, cfg):
    ui.press("AXRadioButton", "World Clock")
    ns = ui.nodes()
    cities = []
    card_parents = set()
    for n in ns:
        value = n.get("value") or n.get("description") or ""
        if n["role"] == "AXStaticText" and ", Sunrise:" in value and (", Sunset:" in value):
            cities.append(value.split(",", 1)[0])
        elif n["role"] == "AXStaticText" and (
            value.startswith(("Sunrise:", "Sunset:")) or re.match(".+, \\d{1,2}:\\d{2}", value)
        ):
            card_parents.add(n.get("parent_id"))
    for parent in card_parents:
        values = [
            n.get("value") or n.get("description") or ""
            for n in ns
            if n.get("parent_id") == parent and n["role"] == "AXStaticText"
        ]
        titles = [v for v in values if re.fullmatch(".+, \\d{1,2}:\\d{2}[\\s\\u202f]*(?:AM|PM)", v)]
        if (
            len(titles) != 1
            or len(values) != 4
            or sum((v.startswith("Sunrise:") for v in values)) != 1
            or (sum((v.startswith("Sunset:") for v in values)) != 1)
        ):
            raise RuntimeError("World clock card incomplete")
        cities.append(titles[0].rsplit(", ", 1)[0])
    if len(cities) != len(set(cities)):
        raise RuntimeError("Duplicate city cards")
    ui.press("AXRadioButton", "Alarms")
    ns = ui.nodes()
    cards = []
    for n in ns:
        if n["role"] == "AXButton" and re.search(", (On|Off)$", str(n.get("description", ""))):
            ss = descendants(ns, n["id"])
            values = [v.get("description") or v.get("value") for v in ss if v["role"] == "AXStaticText"]
            if len(values) != 4:
                raise RuntimeError("Alarm card fields incomplete")
            cards.append((values[1], n["description"], n["description"].endswith(", On")))
    duplicates = {label for label, _, _ in cards if sum((c[0] == label for c in cards)) > 1}
    native = []
    ambiguous = []
    if duplicates:
        try:
            native = [
                (ref, data)
                for ref, data in native_ax_items(ui, "AXButton")
                if re.search(", (On|Off)$", str(data.get("description", "")))
                and any((", " + label + ", " in str(data.get("description", "")) for label in duplicates))
            ]
            if sorted((data.get("description") for _, data in native)) != sorted(
                (d for l, d, _ in cards if l in duplicates)
            ):
                raise RuntimeError("Native alarm inventory differs from AX cards")
        except Exception:
            ambiguous = sorted(duplicates)
    alarms = []
    for index, (label, description, enabled) in enumerate(cards):
        if label in ambiguous:
            continue
        value = description.split(",", 1)[0].replace("\u202f", "").replace(" ", "")
        m = re.fullmatch("(\\d{1,2}):(\\d{2})(AM|PM)", value)
        if not m:
            raise RuntimeError("Alarm time parse failed")
        try:
            h = int(m[1]) % 12 + (12 if m[3] == "PM" else 0)
            minute = int(m[2])
            if label in duplicates:
                ref = [r for r, d in native if d.get("description") == description][
                    sum((c[1] == description for c in cards[:index]))
                ]
                hits = [
                    r
                    for r, d in native_ax_descendants(ui, ref)
                    if d.get("role") == "AXStaticText" and label in (d.get("value"), d.get("description"))
                ]
                if len(hits) != 1 or not ui.c.svc.backend.act(hits[0], "press", None):
                    raise RuntimeError("Alarm AX reference stale")
            else:
                alarm_open(ui, label)
            days = [
                day
                for day, n in zip(
                    ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
                    day_controls(ui),
                )
                if flag(n.get("value"))
            ]
            sound = ui.one("AXPopUpButton").get("value")
            snooze = flag(ui.one("AXCheckBox", "Snooze").get("value"))
            if not sound:
                raise RuntimeError("Alarm sound missing")
            ui.press("AXButton", "Cancel")
            item = dict(
                label=label,
                hour=h,
                minute=minute,
                days=sorted(days),
                enabled=enabled,
                sound=sound,
                snooze=snooze,
            )
            if label in duplicates:
                item["label_occurrence"] = sum((c[0] == label for c in cards[:index])) + 1
            alarms.append(item)
        except Exception:
            if label not in duplicates:
                raise
            ambiguous.append(label)
    if ambiguous:
        return dict(
            cities=sorted(cities),
            alarms=alarms,
            other={},
            terminal_unavailable=cfg["ambiguous_reason"],
            ambiguous_duplicate_labels=sorted(set(ambiguous)),
        )
    other = {}
    for tab in ("Timers", "Stopwatch"):
        ui.press("AXRadioButton", tab)
        ns = ui.nodes()
        other[tab] = sorted(
            (
                str(n.get("title") or n.get("description") or n.get("value"))
                for n in ns
                if n["role"] in ("AXStaticText", "AXButton")
                and (n.get("title") or n.get("description") or n.get("value"))
            )
        )
    ui.press("AXRadioButton", "World Clock" if cfg["show_world_clock"] else "Alarms")
    out = dict(cities=sorted(cities), alarms=alarms, other=other)
    if ambiguous:
        out["terminal_unavailable"] = cfg["ambiguous_reason"]
        out["ambiguous_duplicate_labels"] = sorted(set(ambiguous))
    return out


def export(ui, path, app):
    if path.exists():
        raise RuntimeError("Stale audit export")
    if app == "calendar":
        ui.menu("File", "Export", "Export…")
        ui.save_panel(str(path), "Export")
    else:
        ui.key("a", "cmd")
        ui.menu("File", "Export", "Export vCard…")
        ui.save_panel(str(path))
    for _ in range(30):
        if path.is_file():
            return path.read_bytes()
        time.sleep(0.1)
    raise RuntimeError("Native export not produced")


def collect_contacts(ui, cfg, audit):
    before = take_db(ui, audit, "contacts-before")

    def finish(**evidence):
        after = take_db(ui, audit, "contacts-after")
        if before["tables"] != after["tables"]:
            raise RuntimeError("Contacts audit changed application data")
        return dict(db=before, **evidence)

    ns = ui.list_select("All Contacts", source=True)
    listed = list({n["id"]: n for n in ui.contact_nodes(ns)}.values())
    visible = [n.get("value") for n in listed if n["role"] == "AXStaticText" and n.get("value")]
    identities, listed_groups = contact_ids(before, set(visible), cfg=cfg)
    known = [
        name
        for name in visible
        if any((contact_display_name(r["last"], r["first"], cfg) == name for r in identities))
    ]
    focus = [name for name in known if len(ui.matches(listed, "AXStaticText", name)) == 1]
    if (
        not focus
        and known
        and all(
            (
                sum((contact_display_name(r["last"], r["first"], cfg) == name for r in identities)) > 1
                for name in known
            )
        )
    ):
        before["export_sources"] = sorted({r["source"] for r in identities + listed_groups if "source" in r})
        return finish(
            terminal_unavailable=cfg["ambiguous_reason"], ambiguous_duplicate_names=sorted(set(known))
        )
    if not focus:
        raise RuntimeError("No uniquely identified All Contacts card to focus")
    ui.contact_select(focus[0])
    raw = export(ui, audit / "all.vcf", "contacts")
    parsed = parse(raw, "VCARD")
    result = []
    ambiguous = []

    def card_key(card):
        name = one(card, "N")
        if name is None:
            return None
        parts = split_quoted(name, ";")
        if len(parts) < 2:
            raise ValueError("Malformed contact N property")
        return (unescape(parts[0]), unescape(parts[1]))

    keys = [card_key(card) for card in parsed]
    exported_names = {contact_display_name(*key, cfg) for key in keys if key and any(key)}
    identities, groups = contact_ids(before, exported_names, cfg=cfg)
    blank = [r["id"] for r in identities if not r["last"] and (not r["first"])]
    if None in keys and (not blank):
        raise ValueError("N required")
    expected = Counter(((r["last"], r["first"]) for r in identities if r["last"] or r["first"]))
    exported = Counter((key for key in keys if key and any(key)))
    missing_blank = len(blank) - keys.count(("", ""))
    if not set(focus) <= exported_names or exported != expected or keys.count(None) > missing_blank:
        raise RuntimeError("All Contacts export incomplete/duplicate")
    for card, key in zip(parsed, keys):
        if key is None:
            continue
        matches = [r for r in identities if r["last"] == key[0] and r["first"] == key[1]]
        if len(matches) > 1:
            clean = canonical(card, {"UID", "X-ABUID", "VERSION", "FN"})
            ambiguous.append(dict(name=contact_display_name(key[0], key[1], cfg), card=clean["properties"]))
            continue
        if len(matches) != 1:
            raise RuntimeError("Cannot map exported card to unique DB UID")
        clean = canonical(card, {"UID", "X-ABUID", "VERSION", "FN"})
        fields = clean["properties"]
        result.append(
            dict(
                id=matches[0]["id"],
                name=contact_display_name(matches[0]["last"], matches[0]["first"], cfg),
                card=fields,
            )
        )
    if len({r["id"] for r in result}) != len(result):
        raise RuntimeError("Duplicate All Contacts export UID")
    before["export_sources"] = sorted({r["source"] for r in identities + groups if "source" in r})
    if ambiguous or len(blank) > 1:
        duplicates = {x["name"] for x in ambiguous}
        if len(blank) > 1:
            duplicates.add("")
        return finish(
            items=result,
            terminal_unavailable=cfg["ambiguous_reason"],
            ambiguous_duplicate_names=sorted(duplicates),
            ambiguous_items=ambiguous,
        )
    group_names = Counter((g["name"] for g in groups))
    duplicates = sorted((name for name, count in group_names.items() if count > 1))
    if duplicates:
        return finish(
            items=result, terminal_unavailable=cfg["ambiguous_reason"], ambiguous_duplicate_groups=duplicates
        )
    if missing_blank:
        return finish(
            items=result,
            terminal_unavailable="unnamed_contact",
            unmapped_contact_ids=blank,
            unmapped_cards=[card for card, key in zip(parsed, keys) if key is None],
        )
    memberships = []
    for i, g in enumerate(groups):
        ns = ui.list_select(g["name"])
        names = {
            contact_display_name(r["last"], r["first"], cfg) for r in identities if r["first"] or r["last"]
        }
        visible = [n for n in ui.contact_nodes(ns) if n["role"] == "AXStaticText" and n.get("value") in names]
        if not visible and any((n.get("value") == "No Cards" for n in ns)):
            members = []
        else:
            if not visible:
                raise RuntimeError("No uniquely identified group card to focus")
            ui.contact_select(visible[0]["value"])
            raw = export(ui, audit / f"group-{i}.vcf", "contacts")
            members = []
            for card in parse(raw, "VCARD"):
                key = card_key(card)
                hit = [r for r in identities if (r["last"], r["first"]) == key]
                if len(hit) != 1:
                    raise RuntimeError("Group member UID missing")
                members.append(hit[0]["id"])
        memberships.append(dict(id=g["id"], name=g["name"], members=sorted(members)))
    return finish(items=result, groups=memberships)
