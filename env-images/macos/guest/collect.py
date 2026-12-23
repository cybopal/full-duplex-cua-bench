"""Run only installed collectors. Each script gets an isolated interpreter and a JSON configuration."""
import json
from pathlib import Path
import runpy
import subprocess
import sys

from . import finder

READERS = {"code", "notes", "preview"}
NATIVE = {"clock", "contacts", "stickies", "textedit", "apple_notes", "reminders"}


def inspect(app, config):
    from .inspection import runtime
    from .inspection.detailed_ui import UI

    if (config["app"] != app or not config.get("batch4") or config.get("batch7")
            or (config.get("batch6") and app != "clock")):
        raise ValueError("unexpected application collection settings")
    root = Path(config["audit_root"])
    if root.resolve() != root or Path.home() / "QA" not in root.parents:
        raise ValueError("unexpected audit path")
    if config.get("batch5") or config.get("batch6"):
        result = runtime.collect(config, ui_factory=UI)
        result["batch6" if config.get("batch6") else "batch5"] = result.pop("batch4")
        return result
    return runtime.collect(config)


def worker(app):
    if app in NATIVE:
        print(json.dumps(inspect(app, json.load(sys.stdin)), ensure_ascii=False))
        return
    from .extended import APPS, applies, collect
    if app in APPS:
        config = json.load(sys.stdin)
        if applies(app, config):
            print(json.dumps(collect(app, config), ensure_ascii=False))
            return
        if app in READERS:
            import io
            sys.stdin = io.StringIO(json.dumps(config))
    if app not in READERS:
        raise ValueError("unknown collector")
    runpy.run_module("guest.read_" + app, run_name="__main__")


def state(app, config):
    from .extended import applies
    extra = applies(app, config)
    if not extra and app not in NATIVE and any(config.get(f"batch{i}") for i in range(3, 8)):
        raise ValueError("unsupported collection variant")
    if not extra and app == "finder":
        return finder.collect(config)
    if not extra and app not in READERS | NATIVE:
        raise ValueError("collector unavailable")
    def failed(message):
        return dict(app=app, collect_ok=False, collect_errors=[f"{app} collector {message}"])

    try:
        result = subprocess.run([sys.executable, "-I", "-B", sys.argv[0], "--collect", app],
                                input=json.dumps(config).encode(), capture_output=True, timeout=240)
    except subprocess.TimeoutExpired:
        return failed("timed out after 240 seconds")
    if result.returncode != 0:
        error = result.stderr[-2048:].decode("utf-8", errors="replace").strip()
        return failed(f"rc={result.returncode}: {error}")
    try:
        data = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        return failed("returned invalid JSON")
    if not isinstance(data, dict):
        return failed("returned a non-object response")
    if app in NATIVE:
        data.update(collect_ok=True, collect_errors=[])
    data["app"] = app
    return data
