"""Bounded file primitives for a fresh, isolated macOS trial."""
import base64
import hashlib
import json
import os
import runpy
import sys
import tempfile
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import time


def run(*argv):
    subprocess.run(argv, check=True, capture_output=True, timeout=45)


def child(path, roots, *, root_ok=False):
    item = Path(path)
    if not item.is_absolute() or item.resolve() != item:
        raise ValueError("expected a canonical path without links")
    if not any(root in item.parents or (root_ok and root == item) for root in roots):
        raise ValueError("path outside trial workspace")
    return item


WORKERS = {"guest.inspection.music_ax", "common.ax_worker", "notes.entry", "notes.read_ax", "notes.pin_ui", "notes.folder_ui",
           "textedit.entry", "textedit.ax_read", "textedit.setup_guest", "reminders.entry", "reminders.native"}
APPLICATIONS = {"apple_notes": "notes", "textedit": "textedit", "reminders": "reminders"}


def worker():
    """Run only an installed helper, using the same isolated interpreter as the service."""
    image, _, module, payload = sys.argv
    if module not in WORKERS:
        raise ValueError("unknown setup helper")
    sys.argv = [image, payload]
    runpy.run_module(module, run_name="__main__")


def configure(app, step):
    module = APPLICATIONS[app] + ".entry"
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "data.json"
        path.write_text(json.dumps(step["data"], ensure_ascii=False), encoding="utf-8")
        if "ui" in step:
            path.with_name("ui.json").write_text(json.dumps(step["ui"], ensure_ascii=False), encoding="utf-8")
        env = os.environ.copy()
        if app == "reminders":
            env["DUPLEXCUA_REMINDER_STORE"] = step["store"]
        result = subprocess.run([sys.executable, "-I", "-B", sys.argv[0], "--worker", module, str(path)],
                                env=env, capture_output=True, timeout=240)
        if result.returncode:
            raise RuntimeError("application setup failed")


def prepare(task):
    config = task["collect"]
    home = Path.home()
    extended = None
    if task["app"] in ("music", "writer", "calc", "impress") or (
        task["app"] in ("finder", "code", "notes") and (config.get("batch3") or config.get("batch6"))
    ):
        from . import extended
        workspace, roots = extended.roots(task["app"], config)
    elif task["app"] in APPLICATIONS or task["app"] in ("clock", "contacts", "stickies"):
        workspace = None
        roots = [home / "QA"]
    elif task["app"] == "preview":
        workspace = None
        roots = [home / "Desktop"]
    elif task["app"] == "notes" and not config.get("batch6"):
        workspace = child(config["vault"], [home / "QA"])
        roots = [workspace, home / "Downloads"]
    elif task["app"] == "code" and not config.get("batch3"):
        configured = Path(config["workspace"])
        if configured.parent != Path("/tmp") or configured.name in ("", ".", ".."):
            raise ValueError("expected a private editor workspace")
        workspace = child(Path("/private/tmp") / configured.name, [Path("/private/tmp")])
        roots = [workspace]
    elif task["app"] == "finder" and not config.get("batch3"):
        workspace = child(config["workspace"], [home / "QA"])
        roots = [workspace, home / ".Trash"]
    else:
        raise ValueError("unsupported application setup")
    for step in task["setup"]:
        kind = step["type"]
        if extended is not None and kind in extended.ACTIONS:
            extended.action(task["app"], config, step)
            continue
        if kind in ("preview", "obsidian", "editor", "clear_clipboard", "clear_editor_storage"):
            from guest.launch import launch
            launch(task["app"], workspace, step)
            continue
        if kind == "clock_view":
            if task["app"] != "clock" or type(step["index"]) is not int or step["index"] != 2:
                raise ValueError("unexpected clock view")
            prefs = home / "Library/Containers/com.apple.clock/Data/Library/Preferences/com.apple.clock"
            run("/usr/bin/defaults", "write", prefs, "LAST_SELECTED_VIEW", "-int", str(step["index"]))
            continue
        if kind == "gui":
            from .inspection.actions import prepare as prepare_ui

            if config["app"] != task["app"] or task["app"] not in ("clock", "contacts", "stickies"):
                raise ValueError("application mismatch")
            audit = child(config["audit_root"], [home / "QA"])
            for action in step["actions"]:
                if action["op"] == "import_file":
                    source, = action["args"]
                    if not child(source, roots).is_file():
                        raise ValueError("missing import file")
            prepare_ui(config, audit, step["actions"])
            continue
        if kind == "application":
            configure(task["app"], step)
            continue
        if kind == "volume":
            name = step["volume"]
            path = Path(step["path"])
            if (not re.fullmatch(r"[A-Za-z0-9_-]+", name) or path.parent != Path("/tmp")
                    or path.suffix != ".dmg" or path.is_symlink() or path.exists()
                    or (Path("/Volumes") / name).exists()):
                raise ValueError("expected a new trial disk image")
            run("/usr/bin/hdiutil", "create", "-size", "20m", "-fs", "HFS+", "-volname", name, path)
            run("/usr/bin/hdiutil", "attach", path)
            roots.append(Path("/Volumes") / name)
            continue
        path = Path(step["path"])
        if task["app"] == "code" and path.is_relative_to("/tmp"):
            path = Path("/private") / path.relative_to("/")
        path = child(path, roots, root_ok=kind in ("workspace", "directory", "open"))
        if kind == "remove_file":
            if path.parent not in (home / "Downloads", home / "Desktop"):
                raise ValueError("unexpected fixture location")
            path.unlink(missing_ok=True)
            continue
        if kind == "workspace":
            if path != workspace:
                raise ValueError("workspace mismatch")
            if workspace.exists():
                if step.get("unlock"):
                    run("/bin/chflags", "-R", "nouchg", workspace)
                shutil.rmtree(workspace)
        elif kind == "directory":
            path.mkdir(parents=True, exist_ok=True)
        elif kind == "file":
            data = base64.b64decode(step["data"], validate=True)
            if hashlib.sha256(data).hexdigest() != step["sha256"]:
                raise ValueError("fixture digest mismatch")
            with path.open("xb") as stream:
                stream.write(data)
        elif kind == "open":
            run("/usr/bin/open", path)
            time.sleep(step["wait_seconds"])
        elif kind == "tags":
            raw = plistlib.dumps(step["tags"], fmt=plistlib.FMT_BINARY)
            run("/usr/bin/xattr", "-wx", "com.apple.metadata:_kMDItemUserTags", raw.hex(), path)
        elif kind == "mtime":
            if not re.fullmatch(r"[0-9]{12}", step["timestamp"]):
                raise ValueError("invalid timestamp")
            run("/usr/bin/touch", "-t", step["timestamp"], path)
        else:
            raise ValueError("unknown setup primitive")
