"""Wait for a stable Obsidian PID; a briefly present process is not readiness."""

import subprocess
import time


def start_obsidian(*, run=subprocess.run, clock=time.monotonic, sleep=time.sleep, wait=40, stable_seconds=5):
    deadline = clock() + wait
    since = None
    last_pid = None
    next_launch = clock()
    while clock() < deadline:
        now = clock()
        proc = run(["pgrep", "-x", "Obsidian"], capture_output=True, text=True, check=False)
        if proc.returncode not in (0, 1):
            raise RuntimeError("Cannot inspect Obsidian process: " + proc.stderr)
        pid = proc.stdout.strip() if proc.returncode == 0 else None
        if pid and pid == last_pid:
            if since is not None and now - since >= stable_seconds:
                return {"pid": pid, "stable_seconds": now - since}
        else:
            last_pid = pid
            since = now if pid else None
        if not pid and now >= next_launch:
            run(["open", "-a", "Obsidian"], check=True, capture_output=True, text=True)
            next_launch = now + 5
        sleep(0.5)
    raise RuntimeError("Obsidian failed to remain running for five seconds within startup deadline")
