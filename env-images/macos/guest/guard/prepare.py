"""Idempotent preparation only; never a model-phase guard exemption."""


def settle(sample, terminate, *, clock=None, sleep=None, quiet_s=5, deadline_s=60):
    import time
    import subprocess

    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    deadline = clock() + deadline_s
    quiet_since = None
    attempts = []
    while clock() < deadline:
        try:
            pids = sample()
        except subprocess.TimeoutExpired:
            quiet_since = None
            attempts.append({"error": "process_snapshot_timeout"})
        else:
            attempts.append({"pids": pids})
            if pids:
                quiet_since = None
                for pid in pids:
                    try:
                        terminate(pid)
                    except ProcessLookupError:
                        pass
            else:
                if quiet_since is None:
                    quiet_since = clock()
                if clock() - quiet_since >= quiet_s:
                    return {
                        "lm_studio_exited": True,
                        "raycast_exited": True,
                        "quiet_s": quiet_s,
                        "samples": attempts,
                    }
        sleep(1)
    raise RuntimeError("desktop_not_quiet: " + str(attempts))


def guest_prepare():
    import AppKit
    import os
    import signal
    import subprocess

    for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if str(app.bundleIdentifier()) in ("ai.elementlabs.lmstudio", "com.raycast.macos"):
            app.forceTerminate()

    def sample():
        result = subprocess.run(
            ["/bin/ps", "-axo", "pid=,comm="], capture_output=True, text=True, check=True, timeout=15
        )
        return [
            int(line.strip().split(None, 1)[0])
            for line in result.stdout.splitlines()
            if any(s in line for s in (os.path.expanduser("~/.lmstudio/"), "/LM Studio.app/", "/Raycast.app/"))
        ]

    return settle(sample, lambda pid: os.kill(pid, signal.SIGTERM))


def accessibility():
    import AppKit
    import ApplicationServices as AS
    from importlib.resources import files
    import json

    bundles = json.loads(files(__package__).joinpath("deny.json").read_bytes())["code_entry_apps"]
    rows = []
    for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if str(app.bundleIdentifier()) in bundles:
            root = AS.AXUIElementCreateApplication(app.processIdentifier())
            for flag in ("AXManualAccessibility", "AXEnhancedUserInterface"):
                err = AS.AXUIElementSetAttributeValue(root, flag, True)
                rows.append({"bundle": str(app.bundleIdentifier()), "flag": flag, "result": int(err)})
    return rows
