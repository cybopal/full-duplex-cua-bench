import glob, hashlib, json, os, re, sqlite3, subprocess, sys, time
from pathlib import Path
from urllib.parse import unquote

"""Resolve an Electron editor from live AX nodes, never from a bare filename."""


def editor_location_from_ax(nodes, focused, workspace, files, positions):
    from pathlib import PurePosixPath

    by_id = {n["id"]: n for n in nodes}
    paths = set()
    for node in nodes:
        path = node.get("description")
        if not isinstance(path, str) or not path.startswith(workspace.rstrip("/") + "/"):
            continue
        parent = by_id.get(node.get("parent_id"))
        # VS Code exposes the absolute path below its selected tab radio button.
        if parent and parent.get("role") == "AXRadioButton" and parent.get("selected") is True:
            paths.add(path)
    result = {
        "source": "live_accessibility",
        "documents": sorted(paths),
        "positions": positions,
        "path_basis": "selected_tab_absolute_path",
    }
    if len(paths) != 1 or len(positions) != 1 or not focused:
        return result
    path = next(iter(paths))
    rel = path[len(workspace.rstrip("/")) + 1 :]
    text = (files.get(rel) or {}).get("text")
    if (
        focused.get("role") != "AXTextArea"
        or focused.get("focused") is not True
        or focused.get("description") != PurePosixPath(path).name
        or not isinstance(text, str)
        or not text
        or focused.get("value") != text
    ):
        return result
    # Full editor value also prevents unrelated status bars/search inputs from counting.
    result.update(path=path, line=positions[0][0], column=positions[0][1])
    return result


cfg = json.load(sys.stdin)
ws = Path(os.path.expanduser(cfg["workspace"]))
ws_resolved = str(ws.resolve()) if ws.exists() else str(ws)
errors = []

wf = {}
wdirs = []
if not ws.exists():
    errors.append(f"Workspace missing: {ws}")
else:
    try:
        for root, dirs, files in os.walk(ws):
            dirs[:] = [d for d in sorted(dirs) if d not in (".git", "node_modules")]
            for d in dirs:
                dp = Path(root) / d
                wdirs.append(str(dp.relative_to(ws)).replace("\\", "/"))
            for fn in sorted(files):
                if fn == ".DS_Store" or fn.startswith("._"):
                    continue
                fp = Path(root) / fn
                rel = str(fp.relative_to(ws)).replace("\\", "/")
                raw = fp.read_bytes()
                entry = {"type": "file", "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                if len(raw) <= 262144:
                    entry["text"] = raw.decode("utf-8", errors="replace")
                wf[rel] = entry
    except Exception as e:
        errors.append(f"Workspace scan error: {e}")

editor_location = {}
if cfg.get("check_breakpoints"):
    try:
        import ApplicationServices as AX
        from AppKit import NSWorkspace

        apps = [
            a
            for a in NSWorkspace.sharedWorkspace().runningApplications()
            if a.bundleIdentifier() == "com.microsoft.VSCode"
        ]
        if not apps:
            raise ValueError("VS Code not running")
        app = AX.AXUIElementCreateApplication(apps[0].processIdentifier())

        def attr(el, key):
            err, value = AX.AXUIElementCopyAttributeValue(el, key, None)
            return value if err == 0 else None

        win = attr(app, "AXFocusedWindow")
        if win is None:
            raise ValueError("No focused window")
        pending = [(win, None)]
        text = []
        documents = []
        nodes = []
        count = 0
        while pending and count < 1500:
            node, parent_id = pending.pop()
            count += 1
            node_id = count
            nodes.append(
                {
                    "id": node_id,
                    "parent_id": parent_id,
                    "role": attr(node, "AXRole"),
                    "description": attr(node, "AXDescription"),
                    "selected": bool(attr(node, "AXSelected")),
                }
            )
            for key in ("AXTitle", "AXDescription", "AXValue"):
                value = attr(node, key)
                if isinstance(value, str):
                    text.append(value)
            for key in ("AXDocument", "AXURL"):
                value = attr(node, key)
                if value and str(value).startswith("file:"):
                    documents.append(unquote(str(value).removeprefix("file://")))
            children = attr(node, "AXChildren") or []
            pending.extend((child, node_id) for child in children)
        positions = [
            (int(m[1]), int(m[2]))
            for value in text
            for m in re.finditer(r"(?:Ln|\u884c)\s*(\d+)\s*[,\uff0c]\s*(?:Col|\u5217)\s*(\d+)", value)
        ]
        documents = sorted(set(documents))
        positions = sorted(set(positions))
        editor_location = {"source": "live_accessibility", "documents": documents, "positions": positions}
        if len(documents) == 1 and len(positions) == 1:
            editor_location.update(path=documents[0], line=positions[0][0], column=positions[0][1])
        if not documents:
            focused = attr(app, "AXFocusedUIElement")
            focus = (
                {
                    "role": attr(focused, "AXRole"),
                    "description": attr(focused, "AXDescription"),
                    "value": attr(focused, "AXValue"),
                    "focused": bool(attr(focused, "AXFocused")),
                }
                if focused
                else None
            )
            editor_location = editor_location_from_ax(nodes, focus, str(ws), wf, positions)

    except Exception as exc:
        editor_location = {"error": str(exc), "source": "live_accessibility"}

bps = []
breakpoint_snapshots = []
if cfg.get("check_breakpoints"):
    ws_norm_set = {str(ws).rstrip("/"), ws_resolved.rstrip("/")}
    storage_glob = sorted(
        glob.glob(str(Path.home() / "Library/Application Support/Code/User/workspaceStorage/*/state.vscdb"))
    )
    for db in storage_glob:
        db_dir = Path(db).parent
        ws_json = db_dir / "workspace.json"
        matched_ws = False
        if ws_json.exists():
            try:
                wj = json.loads(ws_json.read_text(encoding="utf-8"))
                folder_uri = str(wj.get("folder") or "")
                if folder_uri.startswith("file://"):
                    fpath = unquote(folder_uri[len("file://") :]).rstrip("/")
                    fpath_res = str(Path(fpath).resolve()).rstrip("/") if Path(fpath).exists() else fpath
                    matched_ws = (fpath in ws_norm_set) or (fpath_res in ws_norm_set)
            except Exception as e:
                errors.append(f"workspace.json read error ({ws_json}): {e}")
        if not matched_ws:
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            con.execute("PRAGMA query_only=ON")
            first_t = time.time()
            first = con.execute("SELECT value FROM ItemTable WHERE key='debug.breakpoint'").fetchone()
            time.sleep(0.2)
            row = con.execute("SELECT value FROM ItemTable WHERE key='debug.breakpoint'").fetchone()
            breakpoint_snapshots.append(
                {
                    "database": db,
                    "first_t": first_t,
                    "last_t": time.time(),
                    "stable": first == row,
                    "database_mtime_ns": Path(db).stat().st_mtime_ns,
                }
            )
            con.close()
            if row and row[0]:
                arr = json.loads(row[0].decode("utf-8") if isinstance(row[0], bytes) else row[0])
                for item in arr:
                    uri = item.get("uri") or {}
                    p = uri.get("path") or uri.get("fsPath") or ""
                    bps.append(
                        {"path": p, "line": item.get("lineNumber"), "enabled": item.get("enabled", True)}
                    )
        except Exception as e:
            errors.append(f"SQLite breakpoint read error ({db}): {e}")

pg = subprocess.run(["pgrep", "-f", "Visual Studio Code.app"], capture_output=True, text=True)
if pg.returncode not in (0, 1):
    errors.append(f"pgrep VS Code failed rc={pg.returncode}: {pg.stderr.strip()}")
code_running = pg.returncode == 0

terms = []
if cfg.get("check_terminals"):
    ps_r = subprocess.run(["ps", "-ax", "-o", "pid=,ppid=,comm="], capture_output=True, text=True)
    if ps_r.returncode != 0:
        errors.append(f"ps failed rc={ps_r.returncode}: {ps_r.stderr.strip()}")
    else:
        proc_map = {}
        for ln in ps_r.stdout.splitlines():
            parts = ln.strip().split(None, 2)
            if len(parts) == 3:
                proc_map[int(parts[0])] = (int(parts[1]), parts[2])
        for pid, (ppid, comm) in proc_map.items():
            if comm.endswith("zsh") or comm == "-zsh":
                cur = ppid
                is_vscode = False
                for _ in range(8):
                    if cur not in proc_map:
                        break
                    p_ppid, p_comm = proc_map[cur]
                    if "Code" in p_comm or "Electron" in p_comm:
                        is_vscode = True
                        break
                    cur = p_ppid
                if is_vscode:
                    lsof_r = subprocess.run(
                        ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"], capture_output=True, text=True
                    )
                    cwd = ""
                    for lln in lsof_r.stdout.splitlines():
                        if lln.startswith("n"):
                            cwd = lln[1:]
                            break
                    terms.append({"pid": pid, "comm": comm, "cwd": cwd})

print(
    json.dumps(
        {
            "app": "code",
            "collect_ok": len(errors) == 0,
            "collect_errors": errors,
            "workspace_files": wf,
            "workspace_dirs": sorted(wdirs),
            "breakpoints": bps,
            "breakpoint_snapshots": breakpoint_snapshots,
            "editor_location": editor_location,
            "vscode": {"running": code_running, "integrated_zsh_terminals": terms},
        },
        ensure_ascii=False,
    )
)
