"""Launch the native application from typed inputs on a disposable guest."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

from .obsidian import start_obsidian

CODE = "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"


def run(*args, data=None, check=True):
    return subprocess.run(args, input=data, check=check, capture_output=True, timeout=45)


def stop(name, wait):
    run("/usr/bin/pkill", "-x", name, check=False)
    time.sleep(wait)


def settings(relative):
    root = Path.home() / "Library/Application Support"
    path = root / relative
    if path.resolve() != path:
        raise ValueError("linked application settings")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def reopen():
    run("/usr/bin/open", "-a", "Obsidian")
    for i in range(1, 31):
        if run("/usr/bin/pgrep", "-x", "Obsidian", check=False).returncode == 0:
            time.sleep(1)
            if run("/usr/bin/pgrep", "-x", "Obsidian", check=False).returncode == 0:
                break
        if i in (8, 16):
            run("/usr/bin/open", "-a", "Obsidian")
        time.sleep(.5)
    time.sleep(2)


def launch(app, workspace, step):
    kind = step["type"]
    if app == "preview" and kind == "clear_clipboard":
        run("/usr/bin/pbcopy", data=b"")
    elif app == "preview" and kind == "preview":
        stop("Preview", .3)
        if step["file"]:
            path = Path(step["file"])
            if path.parent != Path.home() / "Desktop" or path.resolve() != path or path.suffix != ".pdf":
                raise ValueError("invalid preview file")
            run("/usr/bin/open", "-a", "Preview", path)
            time.sleep(2)
    elif app == "notes" and kind == "obsidian":
        if step["layout"] is not None:
            (workspace / ".obsidian/workspace.json").write_text(json.dumps(step["layout"]))
        cfg = settings("obsidian/obsidian.json")
        vault = {"path": str(workspace), "ts": int(time.time()*1000), "open": True}
        cfg.write_text(json.dumps({"vaults": {step["vault_id"]: vault}}))
        stop("Obsidian", .8)
        if step["stable"]:
            start_obsidian()
        else:
            reopen()
        if step["uri"]:
            if not step["uri"].startswith("obsidian://open?"):
                raise ValueError("invalid vault URI")
            run("/usr/bin/open", step["uri"])
            time.sleep(2)
    elif app == "code" and kind == "clear_editor_storage":
        storage = settings("Code/User/workspaceStorage")
        for directory in storage.glob("*"):
            if directory.is_symlink():
                raise ValueError("linked editor workspace")
            if directory.name.startswith("."):
                continue
            if directory.is_dir():
                shutil.rmtree(directory)
            else:
                directory.unlink()
    elif app == "code" and kind == "editor":
        cfg = settings("Code/User/settings.json")
        prefs = json.loads(cfg.read_bytes()) if cfg.exists() else {}
        prefs.update({"security.workspace.trust.enabled": False, "workbench.startupEditor": "none"})
        cfg.write_text(json.dumps(prefs, indent=2))
        stop("Electron", .5)
        root = Path("/tmp") / workspace.name
        run(CODE, "--new-window", root)
        time.sleep(3)
        if step["location"]:
            location = step["location"]
            path = Path(location.rsplit(":", 2)[0])
            if (not re.search(r":\d+:\d+$", location) or not path.is_relative_to(root)
                    or not path.resolve().is_relative_to(workspace)):
                raise ValueError("editor target outside workspace")
            run(CODE, "--goto", location)
            time.sleep(1.5)
    else:
        raise ValueError("unsupported desktop operation")
