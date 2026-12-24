"""Bounded application operations for document, library, vault and workspace inventories."""

import json
from pathlib import Path
import tempfile
import time
from urllib.parse import unquote, urlsplit
import uuid

from . import office, inventory
from .setup import child, run

APPS = set(office.EXTENSIONS) | {"music", "code", "finder", "notes"}
ACTIONS = {
    "office",
    "show_folder",
    "music",
    "playlists",
    "absent",
    "trash",
    "workspace_editor",
    "editor_ready",
    "vault",
}


def applies(app, config):
    return (
        app in office.EXTENSIONS
        or app == "music"
        or app in ("code", "finder")
        and config.get("batch3")
        or app == "notes"
        and config.get("batch6")
    )


def roots(app, config):
    home = Path.home()
    if app not in APPS or config.get("app", app) != app:
        raise ValueError("application mismatch")
    if app in office.EXTENSIONS and not config.get("batch3"):
        workspace = child(config["workspace"], [home / "QA", home / "Desktop"])
        for path in config.get("extra_files", []) + config.get("pdf_paths", []):
            child(path, [home / "Desktop"])
        return workspace, [workspace, home / "Desktop"]
    workspace = child(config["workspace"], [home / "QA"])
    allowed = [workspace]
    if app == "finder":
        allowed += [home / "Desktop", home / "Documents", home / ".Trash"]
    elif app == "notes":
        allowed.append(home / "Downloads")
        child(config["vault"], [workspace])
    elif app != "code":
        allowed.append(home / "Desktop")
    if app == "music" and config.get("batch5"):
        allowed.append(home / "QA/Delivery")
    for path in config["roots"]:
        child(path, allowed, root_ok=True)
    if "document" in config:
        child(config["document"], [workspace])
    if "audit_root" in config:
        child(config["audit_root"], [home / "QA"])
    return workspace, allowed


def track_file(path):
    home = Path.home()
    return child(path, [home / "Music", home / "QA", home / "Desktop"])


def trash(source):
    """Use Finder to preserve the original location of a fixture for Put Back."""
    name = json.dumps(source.name)
    path = json.dumps(str(source))
    run(
        "/usr/bin/osascript",
        "-e",
        f"""tell application "Finder"
activate
if exists (first item of trash whose name is {name}) then error "Trash fixture collision"
repeat 5 times
reveal POSIX file {path}
delay 0.8
tell application "System Events" to tell process "Finder"
click menu bar item "File" of menu bar 1
delay 0.3
try
click menu item "Move to Trash" of menu 1 of menu bar item "File" of menu bar 1
on error
key code 53
end try
end tell
delay 0.8
if exists (first item of trash whose name is {name}) then exit repeat
end repeat
if exists POSIX file {path} then error "Trash source still exists"
if not (exists (first item of trash whose name is {name})) then error "Trash fixture missing"
close every window
open trash
delay 0.5
select (first item of trash whose name is {name})
end tell""",
    )


def action(app, config, step):
    workspace, allowed = roots(app, config)
    kind = step["type"]
    if kind == "office" and app in office.EXTENSIONS:
        office.launch(app, child(step["path"], [workspace]))
    elif kind == "show_folder" and app == "finder":
        path = Path(step["path"])
        if path not in (Path.home() / "Desktop", Path.home() / "Documents"):
            raise ValueError("unknown Finder location")
        run("/usr/bin/open", "-a", "Finder", child(path, allowed, root_ok=True))
    elif kind == "absent":
        if child(step["path"], allowed).exists():
            raise FileExistsError("unexpected output file in fresh trial")
    elif kind == "trash" and app == "finder":
        path = child(step["path"], [Path.home() / "Documents"])
        if not path.is_file():
            raise ValueError("missing source fixture")
        trash(path)
    elif kind == "workspace_editor" and app == "code":
        run(
            "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code",
            "--new-window",
            "--disable-workspace-trust",
            workspace,
        )
    elif kind == "editor_ready" and app == "code":
        inventory.wait_window(app, workspace.name)
    elif kind == "music" and app == "music" and step["wait"] in (0, 10):
        run("/usr/bin/open", "-a", "Music")
        time.sleep(step["wait"])
    elif kind == "playlists" and app == "music":
        from .music import playlists

        playlists(workspace, step)
    elif kind == "vault" and app == "notes":
        from .inspection.detailed_ui import UI
        from .vault_setup import obsidian_setup

        vault = Path(config["vault"])
        if not child(vault / step["active"], [vault]).is_file():
            raise ValueError("missing initial note")
        with tempfile.TemporaryDirectory() as tmp:
            obsidian_setup(UI(app, tmp + "/ax.jsonl"), str(vault), step["active"])
    else:
        raise ValueError("unknown setup action for this application")


def detailed(app, cfg):
    from .inspection import runtime, tabs
    from .inspection.detailed_ui import UI
    from AppKit import NSRunningApplication

    audit = Path(cfg["audit_root"]) / str(uuid.uuid4())
    audit.mkdir(parents=True)
    ui = UI(app, str(audit / "ax.jsonl"))
    ui.collecting = True
    running = bool(NSRunningApplication.runningApplicationsWithBundleIdentifier_(ui.bundle))
    nodes = []
    if running:
        ui.activate()
        nodes = ui.nodes()
    nodes, pending = runtime.preserve_and_dismiss(ui, audit, nodes, cancel_button_dialog=app == "notes")
    windows = [n.get("title") or app for n in nodes if n["role"] == "AXWindow"]
    data = dict(running=running, windows=windows, complete=True, uncommitted_ui=pending)
    if not running or not windows:
        data["terminal_unavailable"] = "application_quit" if not running else "windows_closed"
    if any(
        n["role"] in ("AXSheet", "AXDialog", "AXPopover")
        or n.get("subrole") == "AXDialog"
        or (app == "notes" and n["role"] == "AXButton" and n.get("title") == "Cancel")
        for n in nodes
    ):
        data["terminal_unavailable"] = "uncommitted_dialog"
    data["files"] = runtime.files(cfg["roots"])
    if app == "music":
        if not data.get("terminal_unavailable"):
            from .music import music_read

            before = data["native"] = music_read()
            for track in before["tracks"]:
                data["files"][track["location"]] = runtime.file_entry(track_file(track["location"]))
            after = music_read()
            if any(before[k] != after[k] for k in ("complete", "tracks", "playlists")):
                raise RuntimeError("Music changed during inspection")
        section = "batch5"
    else:
        vault = Path(cfg["vault"])

        def without_settings(files):
            return {
                p: v
                for p, v in files.items()
                if not (Path(p).is_relative_to(vault) and ".obsidian" in Path(p).relative_to(vault).parts)
            }

        data["files"] = without_settings(data["files"])
        if not data.get("terminal_unavailable"):
            tabs.audit(ui, cfg, data)
            if without_settings(runtime.files(cfg["roots"])) != data["files"]:
                data["terminal_unavailable"] = "files_changed_during_audit"
        data["vault_files"] = {
            str(Path(p).relative_to(vault)): v
            for p, v in data["files"].items()
            if Path(p).is_relative_to(vault) and v.get("type") == "file"
        }
        section = "batch6"
    (audit / "snapshot.json").write_text(json.dumps(data, ensure_ascii=False))
    return {section: data, "audit_path": str(audit)}


def collect(app, cfg):
    roots(app, cfg)
    if not cfg.get("batch3") and app in office.EXTENSIONS:
        return office.collect(app, cfg)
    if cfg.get("batch3"):
        data = inventory.collect_files(cfg)
        if app in office.EXTENSIONS:
            if not office.running():
                raise RuntimeError("LibreOffice is not running")
            docs = office.query(app, document=cfg["document"])["documents"]
            if any(row.get("outside_save") for row in docs):
                return dict(app=app, collect_ok=True, collect_errors=[], outside_save=True, batch3=data)
            data["documents"] = docs
            paths = [unquote(urlsplit(row["url"]).path) for row in docs]
            for path in paths:
                child(path, [Path.home() / n for n in ("Desktop", "Documents", "QA", "Downloads")])
            data["files"].update(inventory.read_files(paths))
        result = dict(batch3=data)
    else:
        result = detailed(app, cfg)
    return dict(app=app, collect_ok=True, collect_errors=[], **result)
