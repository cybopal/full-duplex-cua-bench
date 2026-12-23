from pathlib import Path
import json, subprocess, time


def obsidian_setup(ui, vault, active):
    # Stop before writing configuration, so shutdown cannot overwrite it.
    stopped = subprocess.run(["pkill", "-x", "Obsidian"], capture_output=True)
    if stopped.returncode not in (0, 1):
        raise RuntimeError("Cannot stop Obsidian")
    for _ in range(100):
        status = subprocess.run(["pgrep", "-x", "Obsidian"], capture_output=True)
        if status.returncode == 1:
            break
        if status.returncode != 0:
            raise RuntimeError("Cannot inspect Obsidian shutdown")
        time.sleep(0.1)
    else:
        raise RuntimeError("Obsidian did not exit before setup")
    # Explicit source=True avoids Live Preview stripping checkbox markers.
    v = Path(vault)
    (v / ".obsidian").mkdir()
    ws = {
        "main": {
            "id": "main1",
            "type": "split",
            "children": [
                {
                    "id": "tabs1",
                    "type": "tabs",
                    "children": [
                        {
                            "id": "leaf1",
                            "type": "leaf",
                            "state": {
                                "type": "markdown",
                                "state": {"file": active, "mode": "source", "source": True},
                            },
                        }
                    ],
                }
            ],
        },
        "active": "leaf1",
        "lastOpenFiles": [active],
    }
    (v / ".obsidian/workspace.json").write_text(json.dumps(ws))
    # New tabs/splits inherit this vault default, not the initial leaf flag.
    (v / ".obsidian/app.json").write_text(json.dumps({"livePreview": False}))
    cfg = Path.home() / "Library/Application Support/obsidian/obsidian.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.resolve() != cfg:
        raise ValueError("redirected settings")
    cfg.write_text(
        json.dumps({"vaults": {"qa_b5": {"path": vault, "ts": int(time.time() * 1000), "open": True}}})
    )
    ui.activate()
    from urllib.parse import quote

    subprocess.run(["open", "obsidian://open?vault=" + quote(v.name) + "&file=" + quote(active)], check=True)
    time.sleep(2)
