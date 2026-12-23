"""Read the current tab inventory and audit every visible and hidden vault buffer."""

import time
from pathlib import Path


def subtree(ns, root):
    ids = {root}
    for _ in range(60):
        more = ids | {n["id"] for n in ns if n.get("parent_id") in ids}
        if more == ids:
            return [n for n in ns if n["id"] in ids]
        ids = more
    raise RuntimeError("Obsidian hierarchy too deep")


def tab_inventory(ns):
    parents = []
    for n in ns:
        if n["role"] == "AXGroup" and n.get("description") == "New tab":
            if n.get("parent_id") is None:
                raise RuntimeError("Tab bar parent missing")
            if n["parent_id"] not in parents:
                parents.append(n["parent_id"])
    tabs = []
    for bar_index, parent in enumerate(parents):
        siblings = [n for n in ns if n.get("parent_id") == parent]
        position = 0
        for n in siblings:
            if n["role"] != "AXGroup" or not n.get("description") or n["description"] == "New tab":
                continue
            title = n["description"]
            if not any(c["role"] == "AXStaticText" and c.get("value") == title for c in subtree(ns, n["id"])):
                raise RuntimeError("Unrecognized tab header: " + title)
            tabs.append(dict(bar=bar_index, index=position, title=title, node=n))
            position += 1
    return tabs


def signatures(tabs):
    return [(t["bar"], t["index"], t["title"]) for t in tabs]


def pane_region(ns, bar):
    new = [n for n in ns if n["role"] == "AXGroup" and n.get("description") == "New tab"]
    parents = list(dict.fromkeys(n.get("parent_id") for n in new))
    if bar >= len(parents):
        raise RuntimeError("Tab bar disappeared")
    byid = {n["id"]: n for n in ns}
    container = byid[parents[bar]].get("parent_id")
    if container is None:
        raise RuntimeError("Tab pane container missing")
    return subtree(ns, container)


def active_pane(ns, bar):
    region = pane_region(ns, bar)
    buttons = [
        n
        for n in region
        if n["role"] == "AXButton" and str(n.get("description", "")).startswith("Current view:")
    ]
    if len(buttons) != 1:
        return None
    button = buttons[0]
    header = subtree(ns, button["parent_id"])
    titles = [n for n in header if n["role"] == "AXTextArea"]
    if len(titles) != 1:
        return None
    groups = {}
    for n in region:
        if n["role"] == "AXTextArea":
            groups.setdefault(n.get("parent_id"), []).append(n)
    bodies = [a[1] for a in groups.values() if len(a) == 2 and a[0].get("value") == titles[0].get("value")]
    if len(bodies) > 1:
        raise RuntimeError("Multiple bodies in one active pane")
    return dict(
        title=titles[0].get("value"),
        body=bodies[0] if bodies else None,
        reading="Current view: reading" in button.get("description", ""),
    )


def poll(ui, title, bar, body=False):
    for _ in range(40):
        ns = ui.nodes()
        pane = active_pane(ns, bar)
        if pane and pane["title"] == title and (not body or pane["body"] is not None):
            return ns, pane
        time.sleep(0.1)
    raise RuntimeError("Requested Obsidian pane not ready: " + title)


def source_toggle(ui):
    ui.key("p", "cmd")
    for _ in range(40):
        ns = ui.nodes()
        fields = [n for n in ns if n["role"] == "AXTextField"]
        if len(fields) == 1 and fields[0].get("focused") is True:
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("Command palette input unavailable")
    # Electron AXValue writes race the driver's synchronous readback. Use the
    # observed focused palette input, then wait for the exact filtered command.
    ui.key("a", "cmd")
    ui.type("Toggle Live Preview")
    for _ in range(40):
        ns = ui.nodes()
        tails = [n for n in ns if n["role"] == "AXStaticText" and n.get("value") == "/Source mode"]
        if len(tails) == 1:
            row = [
                n
                for n in ns
                if n.get("parent_id") == tails[0].get("parent_id") and n["role"] == "AXStaticText"
            ]
            if "".join(n.get("value", "") for n in row) == "Toggle Live Preview/Source mode":
                ui.key("return")
                return
        time.sleep(0.1)
    raise RuntimeError("Source mode command not uniquely exposed")


def empty_placeholder(ui, tab, original):
    # Called only after selecting this slot and ruling out a vault No file.md.
    # Absence of a body alone is insufficient (reading view also has no body).
    for _ in range(40):
        ns = ui.nodes()
        if signatures(tab_inventory(ns)) != original:
            raise RuntimeError("Tab inventory changed during audit")
        region = pane_region(ns, tab["bar"])
        editors = [
            n
            for n in region
            if n["role"] == "AXTextArea" or str(n.get("description", "")).startswith("Current view:")
        ]
        buttons = {n.get("description") for n in region if n["role"] == "AXButton"}
        empty = any(n["role"] == "AXStaticText" and n.get("value") == "No file is open" for n in region)
        if not editors and (empty or {"New note", "Go to file"} <= buttons):
            return
        time.sleep(0.1)
    raise RuntimeError("No file tab is not a verified empty view")


def audit(ui, cfg, data):
    ns = ui.nodes()
    tabs = tab_inventory(ns)
    original = signatures(tabs)
    data.update(buffers=[], open_files=[], tab_count=len(tabs), empty_tabs=[])
    if not tabs:
        data["terminal_unavailable"] = "no_open_editor"
        return
    vault = Path(cfg["vault"])
    bytitle = {}
    for path in data["files"]:
        p = Path(path)
        if p.is_relative_to(vault) and p.suffix == ".md":
            bytitle.setdefault(p.stem, []).append(path)
    # Unknown/Untitled tabs are observed failures, not lost-collection errors.
    placeholders = {
        (t["bar"], t["index"]) for t in tabs if t["title"] == "No file" and not bytitle.get("No file")
    }
    if any(
        len(bytitle.get(t["title"], [])) != 1 and (t["bar"], t["index"]) not in placeholders for t in tabs
    ):
        data["terminal_unavailable"] = "unsaved_or_unmapped_buffer"
        return
    initial_panes = [active_pane(ns, b) for b in sorted({t["bar"] for t in tabs})]
    data["visible_titles"] = [p["title"] for p in initial_panes if p]
    for tab in tabs:
        current = tab_inventory(ui.nodes())
        if signatures(current) != original:
            raise RuntimeError("Tab inventory changed during audit")
        hit = next(t for t in current if (t["bar"], t["index"]) == (tab["bar"], tab["index"]))
        from .ax_client import center_of

        pos = center_of(hit["node"])
        if not pos:
            raise RuntimeError("Tab rectangle missing")
        ui.check(ui.c.click(*pos))
        if (tab["bar"], tab["index"]) in placeholders:
            empty_placeholder(ui, tab, original)
            data["empty_tabs"].append(dict(bar=tab["bar"], index=tab["index"], title=tab["title"]))
            data["tab_count"] -= 1
            continue
        try:
            ns, pane = poll(ui, tab["title"], tab["bar"])
        except RuntimeError as exc:
            if not str(exc).startswith("Requested Obsidian pane not ready"):
                raise
            # A modal the model left open (e.g. the command palette) swallows the
            # first header click as a backdrop dismiss. Re-select the same tab once.
            current = tab_inventory(ui.nodes())
            if signatures(current) != original:
                raise RuntimeError("Tab inventory changed during audit")
            hit = next(t for t in current if (t["bar"], t["index"]) == (tab["bar"], tab["index"]))
            pos = center_of(hit["node"])
            if not pos:
                raise RuntimeError("Tab rectangle missing")
            ui.check(ui.c.click(*pos))
            ns, pane = poll(ui, tab["title"], tab["bar"])
        reading = pane["reading"]
        toggled = False
        if reading:
            ui.key("e", "cmd")
            ns, pane = poll(ui, tab["title"], tab["bar"], body=True)
        preview = any(n["role"] == "AXGroup" and n.get("description") == "Live Preview" for n in ns)
        if preview:
            source_toggle(ui)
            toggled = True
            ns, pane = poll(ui, tab["title"], tab["bar"], body=True)
            for _ in range(40):
                if not any(n["role"] == "AXGroup" and n.get("description") == "Live Preview" for n in ns):
                    break
                time.sleep(0.1)
                ns, pane = poll(ui, tab["title"], tab["bar"], body=True)
            else:
                raise RuntimeError("Source mode did not become ready")
        if pane["body"] is None:
            raise RuntimeError("Source body missing")
        live = ui.obsidian_read_node(pane["body"])
        path = bytitle[tab["title"]][0]
        data["buffers"].append(dict(path=path, live=live, bar=tab["bar"], index=tab["index"]))
        data["open_files"].append(path)
        # Restore each view without saving or changing any document contents.
        if toggled:
            source_toggle(ui)
        if reading:
            ui.key("e", "cmd")
    if signatures(tab_inventory(ui.nodes())) != original:
        raise RuntimeError("Tab inventory changed")
    data["open_files"] = sorted(set(data["open_files"]))
    if not data["buffers"]:
        data["terminal_unavailable"] = "no_open_editor"
