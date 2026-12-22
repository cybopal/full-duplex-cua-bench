import hashlib, json, os, subprocess, sys
from pathlib import Path

cfg = json.load(sys.stdin)
vault = Path(os.path.expanduser(cfg["vault"]))
extra_files = [Path(os.path.expanduser(p)) for p in cfg.get("extra_files", [])]
errors = []

vf = {}
if not vault.exists():
    errors.append(f"Vault directory missing: {vault}")
else:
    try:
        for root, dirs, files in os.walk(vault):
            dirs[:] = [d for d in sorted(dirs) if d != ".obsidian"]
            for fn in sorted(files):
                if fn == ".DS_Store" or fn.startswith("._"):
                    continue
                fp = Path(root) / fn
                rel = str(fp.relative_to(vault)).replace("\\", "/")
                raw = fp.read_bytes()
                entry = {"exists": True, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                if fp.suffix.lower() in (".md", ".txt", ".json"):
                    entry["text"] = raw.decode("utf-8", errors="replace")
                vf[rel] = entry
    except Exception as e:
        errors.append(f"Vault scan error: {e}")

ef = {}
for p in extra_files:
    try:
        if p.exists() and p.is_file():
            raw = p.read_bytes()
            entry = {"exists": True, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
            if p.suffix.lower() in (".md", ".txt", ".json"):
                entry["text"] = raw.decode("utf-8", errors="replace")
            ef[str(p)] = entry
        else:
            ef[str(p)] = {"exists": False}
    except Exception as e:
        errors.append(f"Extra file read error ({p}): {e}")
        ef[str(p)] = {"exists": False, "error": str(e)}

downloads_dir = Path.home() / "Downloads"
downloads_files = []
if downloads_dir.exists():
    try:
        for p in sorted(downloads_dir.iterdir()):
            if p.name == ".DS_Store" or p.name.startswith("._"):
                continue
            downloads_files.append(p.name)
    except Exception as e:
        errors.append(f"Downloads scan error: {e}")

ws_active = [""]
ws_open_files = []
ws_json = vault / ".obsidian" / "workspace.json"
if ws_json.exists():
    try:
        wj = json.loads(ws_json.read_text(encoding="utf-8"))
        active_id = wj.get("active")

        def walk_leaves(node):
            if not isinstance(node, dict):
                return
            if node.get("type") == "leaf":
                st = node.get("state") or {}
                f = (st.get("state") or {}).get("file") or ""
                if f:
                    ws_open_files.append(f)
                    if node.get("id") == active_id:
                        ws_active[0] = f
            for ch in node.get("children") or []:
                walk_leaves(ch)

        walk_leaves(wj.get("main"))
        if not ws_active[0] and ws_open_files:
            ws_active[0] = ws_open_files[0]
    except Exception as e:
        errors.append(f"workspace.json parse error: {e}")
ws_active_file = ws_active[0]

pg = subprocess.run(["pgrep", "-x", "Obsidian"], capture_output=True, text=True)
if pg.returncode not in (0, 1):
    errors.append(f"pgrep Obsidian failed rc={pg.returncode}: {pg.stderr.strip()}")
obs_running = pg.returncode == 0

print(
    json.dumps(
        {
            "app": "notes",
            "collect_ok": len(errors) == 0,
            "collect_errors": errors,
            "obsidian": {
                "running": obs_running,
                "active_file": ws_active_file,
                "open_files": ws_open_files,
            },
            "vault_files": vf,
            "extra_files": ef,
            "downloads_files": downloads_files,
        },
        ensure_ascii=False,
    )
)
